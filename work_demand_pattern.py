import logging
import time
import traceback
from typing import Dict, Any, List, Optional
from datetime import datetime
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from webdriver_manager.chrome import ChromeDriverManager
from base_scraper import BaseScraper
from database import Database
from config import SCRAPER_CONFIG, SCRAPER_STATUS, get_financial_year
import json

class DemandEmploymentScraper(BaseScraper):
    """Specialized scraper for NREGA MPR reports using Selenium for dropdown and radio button handling"""
    
    def __init__(self, report_config: Dict[str, Any]):
        """
        Initialize MPR scraper with report configuration
        
        Args:
            report_config: Configuration dictionary containing:
                - Report_url: URL to scrape
                - scraper_config: Specific scraping configuration
                - Level: BLOCK or GRAMPANCHAYAT
                - other report metadata
        """
        # Initialize base class
        super().__init__(report_config)
        
        # Extract config parameters
        self.report_id = report_config['id']
        self.report_name = report_config['Report_name']
        self.table_name = report_config['table_name']
        self.schema = report_config['Schema']
        
        # Financial year handling
        self.financial_year = report_config.get('financial_year', get_financial_year())
        
        # Get raw config
        raw_config = report_config.get('scraper_config') or report_config.get('html_parser')
        
        # Parse the config properly
        if isinstance(raw_config, str):
            try:
                self.scraper_config = json.loads(raw_config)
            except Exception as e:
                self.logger.error(f"Failed to parse JSON config: {e}")
                self.logger.error(f"Raw config: {raw_config}")
                self.scraper_config = {}
        else:
            self.scraper_config = raw_config or {}
        
        # Extract column mappings
        self.column_mappings = self.scraper_config.get('column_mappings', {})
        
        # Extract dropdown and radio button configurations
        self.dropdown_config = self.scraper_config.get('dropdown_config', {})
        self.radio_config = self.scraper_config.get('radio_config', {})
        
        # Selenium settings
        self.webdriver_wait = self.scraper_config.get('webdriver_wait', 10)
        self.headless = self.scraper_config.get('headless', True)
        
        # Database connection
        self.db = Database()
        
        # Selenium driver setup is deferred until needed
        self.driver = None
        
        self.logger.info(f"Initialized MPR scraper for report {self.report_id}: {self.report_name}")
        self.logger.info(f"Using financial year: {self.financial_year}")
    
    def setup_driver(self):
        """Initialize Selenium WebDriver with appropriate options"""
        try:
            chrome_options = Options()
            
            if self.headless:
                chrome_options.add_argument("--headless")
                
            # Additional options for stability
            chrome_options.add_argument("--no-sandbox")
            chrome_options.add_argument("--disable-dev-shm-usage")
            chrome_options.add_argument("--disable-gpu")
            chrome_options.add_argument(f"user-agent={SCRAPER_CONFIG['USER_AGENT']}")
            chrome_options.add_argument("--window-size=1920,1080")  # Set window size
            
            # Setup service
            service = Service(ChromeDriverManager().install())
            
            # Initialize driver
            self.driver = webdriver.Chrome(service=service, options=chrome_options)
            self.driver.maximize_window()
            
            # Set implicit wait
            self.driver.implicitly_wait(5)
            
            return True
            
        except Exception as e:
            self.logger.error(f"Error setting up WebDriver: {str(e)}")
            self.logger.error(traceback.format_exc())
            return False
    
    def close_driver(self):
        """Safely close the WebDriver"""
        if self.driver:
            try:
                self.driver.quit()
            except Exception as e:
                self.logger.error(f"Error closing WebDriver: {str(e)}")
            finally:
                self.driver = None
    
    def scrape_data(self) -> bool:
        """
    Main method to scrape data based on dropdown and radio button selections
    
    Returns:
        bool: True if scraping succeeded, False otherwise
    """
        success = False
        try:
            # Initialize database table
            if not self.create_table_from_schema():
                self.logger.error("Failed to create database table")
                return False
        
            # Update report status to IN_PROGRESS
            self.db.update_report_status(self.report_id, SCRAPER_STATUS['IN_PROGRESS'])
        
            # Check if this financial year's data is already scraped
            if self.check_data_exists():
                self.logger.info(f"Data for financial year {self.financial_year} already exists in the database")
                self.db.update_report_status(self.report_id, SCRAPER_STATUS['COMPLETED'])
                return True
        
            # Setup WebDriver
            if not self.setup_driver():
                self.logger.error("Failed to set up WebDriver")
                return False
        
            # Start scraping process
            self.logger.info(f"Starting MPR scraping for URL: {self.url}")
        
            try:
                # Load the page first to check if radio buttons exist for this financial year
                self.driver.get(self.url)
                self.logger.info(f"Loaded URL to check for radio buttons: {self.url}")
            
                # Find and select dropdown for financial year ----------- No dropdown this time
                dropdown_id = self.dropdown_config.get('id', 'ContentPlaceHolder1_ddfin')
                dropdown = WebDriverWait(self.driver, self.webdriver_wait).until(
                EC.presence_of_element_located((By.ID, dropdown_id))
                )
            
                # Select financial year
                select = Select(dropdown)
                try:
                    select.select_by_visible_text(self.financial_year)
                    self.logger.info(f"Selected financial year: {self.financial_year}")
                except Exception as e:
                    self.logger.error(f"Error selecting financial year {self.financial_year}: {e}")
                   
            
                # Wait for page to update after year selection
                time.sleep(5)
            ##--------------------------- 3 sets of radio buttons

                # Check if radio buttons exist for this financial year
                radio_buttons = self.driver.find_elements(By.XPATH, "//input[@type='radio'][@name='ctl00$ContentPlaceHolder1$Rdbutton']")
            
                # If we have radio buttons, process each one
                if len(radio_buttons) >= 2:  # At least two radio buttons to be meaningful
                    self.logger.info(f"Found {len(radio_buttons)} radio buttons for year {self.financial_year}")
                
                    # Define default radio options if none specified in config
                    default_options = [
                    {"value": "1", "name": "All"},
                    {"value": "2", "name": "SC"},
                    {"value": "3", "name": "ST"},
                    {"value": "4", "name": "Other"}
                    ]
                
                    # Get radio options from config or use defaults
                    radio_options = self.radio_config.get('options', default_options)
                
                    # Process each radio option
                    self.logger.info(f"Processing {len(radio_options)} radio options")
                
                    for option in radio_options:
                        option_value = option.get('value')
                        option_name = option.get('name', option_value)
                    
                        self.logger.info(f"Processing option: {option_name} (value: {option_value})")
                    
                        # Map option name to category value
                        category = self.map_option_to_category(option_name)
                    
                        # Process the page with this radio option
                        data = self.process_page(option_value, category)
            ##------- Repeat till here for every radio button sets
            # ---- no need for below if-else block till "No data Extracted"        
                        if data:
                            self.logger.info(f"Extracted {len(data)} rows for category {category}")
                            if self.save_data(data):
                                self.logger.info(f"Successfully saved data for category {category}")
                                success = True
                            else:
                                self.logger.error(f"Failed to save data for category {category}")
                        else:
                            self.logger.warning(f"No data extracted for category {category}")
                        
                        # Add delay between requests
                        time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                else:
                    # No radio buttons found - just process the default view
                    self.logger.info(f"No radio buttons found for year {self.financial_year}. Processing single view.")
                ### ------ No need for default view filter

                    # Process with default view (no radio button selection)
                    data = self.process_page(None, "ALL")  # Use "ALL" as default category
                
                    if data:
                        self.logger.info(f"Extracted {len(data)} rows for default view")
                        if self.save_data(data):
                            self.logger.info("Successfully saved data for default view")
                            success = True
                        else:
                            self.logger.error("Failed to save data for default view")
                    else:
                        self.logger.warning("No data extracted for default view")
            
                # Set final status
                if success:
                    self.db.update_report_status(self.report_id, SCRAPER_STATUS['COMPLETED'])
                    self.logger.info("Scraping completed successfully")
                else:
                    self.db.update_report_status(self.report_id, SCRAPER_STATUS['NO_DATA'])
                    self.logger.error("No data was extracted or saved")
            
            except Exception as e:
                self.logger.error(f"Error during scraping: {str(e)}")
                self.logger.error(traceback.format_exc())
                self.db.update_report_status(self.report_id, SCRAPER_STATUS['FAILED'], str(e))
                success = False
        
            finally:
                # Always close the driver
                self.close_driver()
        
            return success
        
        except Exception as e:
            self.logger.error(f"Uncaught error in scrape_data: {str(e)}")
            self.logger.error(traceback.format_exc())
        
            # Update status to FAILED
            if hasattr(self, 'db') and self.db:
                self.db.update_report_status(self.report_id, SCRAPER_STATUS['FAILED'], str(e))
        
            return False
    
        finally:
            # Close database connection
            if hasattr(self, 'db') and self.db:
                self.db.close()
    
        
    # def scrape_data(self) -> bool:
    #     """
    #     Main method to scrape data based on dropdown and radio button selections
        
    #     Returns:
    #         bool: True if scraping succeeded, False otherwise
    #     """
    #     success = False
    #     try:
    #         # Initialize database table
    #         if not self.create_table_from_schema():
    #             self.logger.error("Failed to create database table")
    #             return False
            
    #         # Update report status to IN_PROGRESS
    #         self.db.update_report_status(self.report_id, SCRAPER_STATUS['IN_PROGRESS'])
            
    #         # Check if this financial year's data is already scraped
    #         if self.check_data_exists():
    #             self.logger.info(f"Data for financial year {self.financial_year} already exists in the database")
    #             self.db.update_report_status(self.report_id, SCRAPER_STATUS['COMPLETED'])
    #             return True
            
    #         # Setup WebDriver
    #         if not self.setup_driver():
    #             self.logger.error("Failed to set up WebDriver")
    #             return False
            
    #         # Start scraping process
    #         self.logger.info(f"Starting MPR scraping for URL: {self.url}")
            
    #         try:
    #             # Define default radio options if none specified in config
    #             default_options = [
    #                 {"value": "All", "name": "All"},
    #                 {"value": "SC", "name": "SC"},
    #                 {"value": "ST", "name": "ST"},
    #                 {"value": "Other", "name": "Other"}
    #             ]
                
    #             # Get radio options from config or use defaults
    #             radio_options = self.radio_config.get('options', default_options)
                
    #                 # if not radio_options:
    #                 #     self.logger.info("No radio options specified, using default selection")
    #                 #     # Process with default selection
    #                 #     data = self.process_page(None, None)
    #              #        if data:
    #                 #         if self.save_data(data):
    #                 #             self.logger.info(f"Successfully saved {len(data)} rows with default selection")
    #                 #             success = True
    #                 #         else:
    #                 #             self.logger.error("Failed to save data with default selection")
    #                     # else:
    #                     # Process each radio option
    #             self.logger.info(f"Processing {len(radio_options)} radio options")

    #             if radio_options:    
    #                 for option in radio_options:
    #                     option_value = option.get('value')
    #                     option_name = option.get('name', option_value)
                        
    #                     self.logger.info(f"Processing option: {option_name} (value: {option_value})")
                        
    #                     # Map option name to category value
    #                     category = self.map_option_to_category(option_name)
                        
    #                     # Process the page with this radio option
    #                     data = self.process_page(option_value, category)
                        
    #                     if data:
    #                         self.logger.info(f"Extracted {len(data)} rows for category {category}")
    #                         if self.save_data(data):
    #                             self.logger.info(f"Successfully saved data for category {category}")
    #                             success = True
    #                         else:
    #                             self.logger.error(f"Failed to save data for category {category}")
    #                     else:
    #                         self.logger.warning(f"No data extracted for category {category}")
                            
    #                     # Add delay between requests
    #                     time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
    #             else:
    #                 # No radio buttons found - just process the default view
    #                 self.logger.info(f"No radio buttons found for year {self.financial_year}. Processing single view.")
                
    #                 # Process with default view (no radio button selection)
    #                 data = self.process_page(None, "ALL")  # Use "ALL" as default category
                
    #                 if data:
    #                     self.logger.info(f"Extracted {len(data)} rows for default view")
    #                     if self.save_data(data):
    #                         self.logger.info("Successfully saved data for default view")
    #                         success = True
    #                     else:
    #                         self.logger.error("Failed to save data for default view")
    #                 else:
    #                     self.logger.warning("No data extracted for default view")

    #                 # Set final status
    #                 if success:
    #                     self.db.update_report_status(self.report_id, SCRAPER_STATUS['COMPLETED'])
    #                     self.logger.info("Scraping completed successfully")
    #                 else:
    #                     self.db.update_report_status(self.report_id, SCRAPER_STATUS['NO_DATA'])
    #                     self.logger.error("No data was extracted or saved")
                
    #         except Exception as e:
    #             self.logger.error(f"Error during scraping: {str(e)}")
    #             self.logger.error(traceback.format_exc())
    #             self.db.update_report_status(self.report_id, SCRAPER_STATUS['FAILED'], str(e))
    #             success = False
            
    #         finally:
    #             # Always close the driver
    #             self.close_driver()
            
    #         return success
            
    #     except Exception as e:
    #         self.logger.error(f"Uncaught error in scrape_data: {str(e)}")
    #         self.logger.error(traceback.format_exc())
            
    #         # Update status to FAILED
    #         if hasattr(self, 'db') and self.db:
    #             self.db.update_report_status(self.report_id, SCRAPER_STATUS['FAILED'], str(e))
            
    #         return False
        
    #     finally:
    #         # Close database connection
    #         if hasattr(self, 'db') and self.db:
    #             self.db.close()


    ### ------- Map option will be there for all three sets of radio buttons
    def map_option_to_category(self, option_name: str) -> str:
        """
        Map the radio button option name to category value
        
        Args:
            option_name: The name of the radio button option
            
        Returns:
            str: The category value for the database
        """
        option_mapping = {
            "All": "ALL",
            "SC": "SC",
            "ST": "ST",
            "Other": "OTHER",
            # Add any other mappings needed
        }
        
        return option_mapping.get(option_name, option_name.upper())
    
    def process_page(self, radio_option: Optional[str], category: Optional[str] = None) -> List[Dict[str, Any]]:
        """
    Process page with radio button selection
    
    Args:
        radio_option: Value of the radio button to select (or None if no selection needed)
        category: Category name to add to data records
        
    Returns:
        List of dictionaries with extracted data
    """
        try:
            # Load the page
            self.driver.get(self.url)
            self.logger.info(f"Loaded URL: {self.url}")
    
            # Wait for the page to load
            wait = WebDriverWait(self.driver, self.webdriver_wait)
    
            # Find and select dropdown for financial year
            dropdown_id = self.dropdown_config.get('id', 'ContentPlaceHolder1_ddfin')
            dropdown = wait.until(EC.presence_of_element_located((By.ID, dropdown_id)))
            self.logger.info(f"Found dropdown with id: {dropdown_id}")
    
            # Select financial year
            select = Select(dropdown)
            try:
                select.select_by_visible_text(self.financial_year)
                self.logger.info(f"Selected financial year: {self.financial_year}")
            except Exception as e:
                self.logger.error(f"Error selecting financial year {self.financial_year}: {e}")
            # # Try different format (YYYY-YY) as fallback
            # try:
            #     # Convert YYYY-YYYY to YYYY-YY
            #     year_parts = self.financial_year.split('-')
            #     if len(year_parts) == 2:
            #         short_year = f"{year_parts[0]}-{year_parts[1][2:]}"
            #         select.select_by_visible_text(short_year)
            #         self.logger.info(f"Selected financial year using short format: {short_year}")
            # except Exception as e2:
            #     self.logger.error(f"Error selecting alternative financial year format: {e2}")
            #     # List available options for debugging
            #     options = [o.text for o in select.options]
            #     self.logger.info(f"Available financial year options: {options}")
            #     # If available, select the first option
            #     if options:
            #         select.select_by_visible_text(options[0])
            #         self.logger.info(f"Selected first available financial year: {options[0]}")
    
            # Wait for page to update after year selection
            time.sleep(3)
    
            # Check if any radio buttons exist
            all_radios = self.driver.find_elements(By.XPATH, "//input[@type='radio'][@name='ctl00$ContentPlaceHolder1$Rdbutton']")
            self.logger.info(f"Found {len(all_radios)} radio buttons on page")
        
            # Only try to select a radio button if both conditions are met:
            # 1. Radio buttons exist on the page
            # 2. A specific radio option was requested
            if all_radios and radio_option:
                self.logger.info(f"Attempting to select radio button with value: {radio_option}")
            
                # Log radio button details for debugging
                for idx, rb in enumerate(all_radios):
                    rb_value = rb.get_attribute("value")
                    rb_id = rb.get_attribute("id")
                    rb_name = rb.get_attribute("name")
                    rb_onclick = rb.get_attribute("onclick")
                    self.logger.info(f"Radio button {idx+1}: value='{rb_value}', id='{rb_id}', name='{rb_name}', onclick='{rb_onclick}'")
            
                # Find and select the specified radio button
                target_radio = None
                for rb in all_radios:
                    if rb.get_attribute("value") == radio_option:
                        target_radio = rb
                        break
                    
                if not target_radio:
                    self.logger.warning(f"Could not find radio button with value: {radio_option}")
                else:
                    # Get radio button ID for direct interaction via JavaScript
                    radio_id = target_radio.get_attribute("id")
                    self.logger.info(f"Found radio button with value '{radio_option}', id: {radio_id}")
                
                    # Click using JavaScript - most reliable method
                    if radio_id:
                        try:
                            # First try direct click via JavaScript
                            self.driver.execute_script(f"document.getElementById('{radio_id}').click();")
                            self.logger.info(f"Clicked radio button with id {radio_id} using JavaScript")
                            time.sleep(3)
                        
                            # If the radio button has a specific postback function, run it
                            if target_radio.get_attribute("onclick") and "__doPostBack" in target_radio.get_attribute("onclick"):
                                # Extract the form details for direct postback
                                id_parts = radio_id.split('_')
                                if len(id_parts) > 1:
                                    numeric_part = id_parts[-1]
                                    # Form the doPostBack call
                                    script = f"__doPostBack('ctl00$ContentPlaceHolder1$Rdbutton${numeric_part}','')"
                                    self.logger.info(f"Executing __doPostBack: {script}")
                                    self.driver.execute_script(script)
                                    time.sleep(5)  # Longer wait for postback
                        except Exception as e:
                            self.logger.error(f"Error with JavaScript click: {e}")
                            # Fallback to standard click as last resort
                            try:
                                # Get a fresh reference to the element
                                fresh_radios = self.driver.find_elements(By.XPATH, f"//input[@id='{radio_id}']")
                                if fresh_radios:
                                    fresh_radios[0].click()
                                    self.logger.info("Clicked radio button using standard click method with fresh reference")
                                    time.sleep(3)
                            except Exception as click_error:
                                self.logger.error(f"Standard click also failed: {click_error}")
            elif not all_radios:
                self.logger.info("No radio buttons found on page for this financial year")
    
            # Wait for data table to load
            table_id = self.scraper_config.get('table_id', 't1')
            try:
                # Wait up to 10 seconds for the table to appear
                wait.until(EC.presence_of_element_located((By.ID, table_id)))
                self.logger.info(f"Found table with id: {table_id}")
        
                # Check if table actually has rows
                table = self.driver.find_element(By.ID, table_id)
                rows = table.find_elements(By.TAG_NAME, 'tr')
                self.logger.info(f"Table has {len(rows)} total rows")
        
                if len(rows) <= 4:  # Assuming at least 4 rows for header
                    self.logger.warning("Table has insufficient data rows")
                    return []
                
                # Log the first 4 rows to see structure
                for i in range(min(4, len(rows))):
                    self.logger.info(f"Row {i+1} Text: {rows[i].text}")
                
                # Extract data from the table
                data = self.extract_table_data(category)
                return data
                
            except Exception as e:
                self.logger.warning(f"Table with id '{table_id}' not found or empty: {e}")
                # Try to take a screenshot for debugging
                try:
                    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                    screenshot_path = f"error_screenshot_{timestamp}.png"
                    self.driver.save_screenshot(screenshot_path)
                    self.logger.info(f"Screenshot saved to {screenshot_path}")
                except Exception as screenshot_error:
                    self.logger.error(f"Error taking screenshot: {screenshot_error}")
                return []

        except Exception as e:
            self.logger.error(f"Error processing page: {str(e)}")
            self.logger.error(traceback.format_exc())
            return []    
    
    # def process_page(self, radio_option: Optional[str], category: Optional[str] = None) -> List[Dict[str, Any]]:
    #     """
    # Process page with radio button selection
    
    # Args:
    #     radio_option: Value of the radio button to select
    #     category: Category name to add to data records
        
    # Returns:
    #     List of dictionaries with extracted data
    # """
    #     try:
    #         # Load the page
    #         self.driver.get(self.url)
    #         self.logger.info(f"Loaded URL: {self.url}")
    
    #         # Wait for the page to load
    #         wait = WebDriverWait(self.driver, self.webdriver_wait)
    
    #         # Find and select dropdown for financial year
    #         dropdown_id = self.dropdown_config.get('id', 'ContentPlaceHolder1_ddfin')
    #         dropdown = wait.until(EC.presence_of_element_located((By.ID, dropdown_id)))
    #         self.logger.info(f"Found dropdown with id: {dropdown_id}")
    
    #         # Select financial year
    #         select = Select(dropdown)
    #         try:
    #             select.select_by_visible_text(self.financial_year)
    #             self.logger.info(f"Selected financial year: {self.financial_year}")
    #         except Exception as e:
    #             self.logger.error(f"Error selecting financial year {self.financial_year}: {e}")
                
                
    
    #         # Wait for page to update after year selection
    #         time.sleep(2)
    
    #         # Handle radio button selection if needed
    #         if radio_option:
    #             try:
    #                 # Get a fresh list of radio buttons (important to prevent stale element errors)
    #                 all_radios = self.driver.find_elements(By.XPATH, "//input[@type='radio']")
    #                 self.logger.info(f"Found {len(all_radios)} total radio buttons on page")
                
    #                 # Log radio button details for debugging
    #                 for idx, rb in enumerate(all_radios):
    #                     rb_value = rb.get_attribute("value")
    #                     rb_id = rb.get_attribute("id")
    #                     rb_name = rb.get_attribute("name")
    #                     rb_onclick = rb.get_attribute("onclick")
    #                     self.logger.info(f"Radio button {idx+1}: value='{rb_value}', id='{rb_id}', name='{rb_name}', onclick='{rb_onclick}'")
                
    #                 # Find the target radio button
    #                 target_radio = None
    #                 for rb in all_radios:
    #                     if rb.get_attribute("value") == radio_option:
    #                         target_radio = rb
    #                         break
                    
    #                 if not target_radio:
    #                     self.logger.warning(f"Could not find radio button with value: {radio_option}")
    #                 else:
    #                     # Get radio button ID for direct interaction via JavaScript
    #                     radio_id = target_radio.get_attribute("id")
    #                     self.logger.info(f"Found radio button with value '{radio_option}', id: {radio_id}")
                    
    #                 # Click using JavaScript - most reliable method
    #                 if radio_id:
    #                     try:
    #                         # First try direct click via JavaScript
    #                         self.driver.execute_script(f"document.getElementById('{radio_id}').click();")
    #                         self.logger.info(f"Clicked radio button with id {radio_id} using JavaScript")
    #                         time.sleep(3)
                            
    #                         # If the radio button has a specific postback function, run it
    #                         if target_radio.get_attribute("onclick") and "__doPostBack" in target_radio.get_attribute("onclick"):
    #                             # Extract the form details for direct postback
    #                             id_parts = radio_id.split('_')
    #                             if len(id_parts) > 1:
    #                                 numeric_part = id_parts[-1]
    #                                 # Form the doPostBack call
    #                                 script = f"__doPostBack('ctl00$ContentPlaceHolder1$Rdbutton${numeric_part}','')"
    #                                 self.logger.info(f"Executing __doPostBack: {script}")
    #                                 self.driver.execute_script(script)
    #                                 time.sleep(5)  # Longer wait for postback
    #                     except Exception as e:
    #                         self.logger.error(f"Error with JavaScript click: {e}")
    #                         # Fallback to standard click as last resort
    #                         try:
    #                             target_radio.click()
    #                             self.logger.info("Clicked radio button using standard click method")
    #                             time.sleep(3)
    #                         except Exception as click_error:
    #                             self.logger.error(f"Standard click also failed: {click_error}")
            
    #             except Exception as e:
    #                 self.logger.error(f"Error handling radio button selection: {e}")
    #                 self.logger.error(traceback.format_exc())
    
    #             # Wait for data table to load
    #             table_id = self.scraper_config.get('table_id', 't1')
    #             try:
    #                 # Wait up to 10 seconds for the table to appear
    #                 wait.until(EC.presence_of_element_located((By.ID, table_id)))
    #                 self.logger.info(f"Found table with id: {table_id}")
        
    #                 # Check if table actually has rows
    #                 table = self.driver.find_element(By.ID, table_id)
    #                 rows = table.find_elements(By.TAG_NAME, 'tr')
    #                 self.logger.info(f"Table has {len(rows)} total rows")
        
    #                 if len(rows) <= 1:
    #                     self.logger.warning("Table has no data rows")
    #                     return []
                
    #                 # Log the first 3 rows to see structure
    #                 for i in range(min(3, len(rows))):
    #                     self.logger.info(f"Row {i+1} Text: {rows[i].text}")
                
    #                 # Extract data from the table
    #                 data = self.extract_table_data(category)
    #                 return data
                
    #             except Exception as e:
    #                 self.logger.warning(f"Table with id '{table_id}' not found or empty: {e}")
    #                 # Try to take a screenshot for debugging
    #                 try:
    #                     timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    #                     screenshot_path = f"error_screenshot_{timestamp}.png"
    #                     self.driver.save_screenshot(screenshot_path)
    #                     self.logger.info(f"Screenshot saved to {screenshot_path}")
    #                 except Exception as screenshot_error:
    #                     self.logger.error(f"Error taking screenshot: {screenshot_error}")
    #                     return []

    #     except Exception as e:
    #         self.logger.error(f"Error processing page: {str(e)}")
    #         self.logger.error(traceback.format_exc())
    #         return []

    def extract_table_data(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        """
    Extract data from the table on the page, handling edge cases for different year structures

    Args:
        category: The category value to add to each row
    
    Returns:
        List of dictionaries with extracted data
    """
        try:
            # Find the table
            table = self.driver.find_element(By.ID, "t1")

            # Get table rows
            rows = table.find_elements(By.TAG_NAME, 'tr')
            total_rows = len(rows)
            self.logger.info(f"Found {total_rows} rows in the table")

            # Skip the first 4 header rows
            skip_rows = self.scraper_config.get('skip_rows', 4)
        
            # Check if this is the special case for 2025-2026
            is_year_2025_2026 = self.financial_year == "2025-2026"
        
            if is_year_2025_2026:
                self.logger.info(f"Special handling for year {self.financial_year}")
            
                # Analyze first row to understand the table structure
                if total_rows > 0:
                    header_row = rows[2] if len(rows) > 2 else None
                    if header_row:
                        header_cells = header_row.find_elements(By.TAG_NAME, 'td')
                        header_text = ' '.join([cell.text.strip() for cell in header_cells]).lower()
                        self.logger.info(f"Header text: {header_text}")
        
            # Extract data from rows
            data = []
            for row_idx, row in enumerate(rows):
                # Skip header rows
                if row_idx < skip_rows:
                    continue
            
                # Get cells in this row
                cells = row.find_elements(By.TAG_NAME, 'td')    
            
                # Skip rows with insufficient cells
                if len(cells) < 2:  # At least need sr_no and district
                    continue
                
                try:
                    # Get sr_no and district text for checking "Total" rows
                    sr_no_text = cells[0].text.strip()
                    district_text = cells[1].text.strip()
                
                    # Improved check for Total rows - check both sr_no and district columns
                    # Also check for variations like "Total:", "Grand Total", etc.
                    row_text = (sr_no_text + " " + district_text).lower()
                    if 'total' in row_text or 'grand total' in row_text:
                        self.logger.info(f"Skipping Total row: {row_text}")
                        continue
                    
                    # Create row data
                    row_data = {
                    'financial_year': self.financial_year
                    }
                
                    # Add category if provided
                    if category:
                        row_data['category'] = category
                
                    # Get sr_no and district
                    sr_no_text = cells[0].text.strip()
                    try:
                        sr_no = int(sr_no_text)
                        row_data['sr_no'] = sr_no
                    except (ValueError, TypeError):
                        # Skip header/total rows
                        if 'total' in sr_no_text.lower() or sr_no_text.lower() == 's.no':
                            continue
                        row_data['sr_no'] = 0  # Default if conversion fails
                
                    # Second cell should be district name
                    district = cells[1].text.strip()
                    if not district:
                        continue
                    row_data['district'] = district
                    
                    # Define months list
                    months = ['april', 'may', 'june', 'july', 'aug', 'sep', 'oct', 'nov', 'dec', 'jan', 'feb', 'mar']
                
                    if is_year_2025_2026:
                        # For 2025-2026 - special handling
                    
                        # For this year, we know the structure is:
                        # April has both projected and generated (columns 2-3)
                        # May-March have projected only (columns starting at 4)
                    
                        # 1. Handle April - both projected and generated
                        if len(cells) > 3:
                            proj_april = cells[2].text.strip()
                            gen_april = cells[3].text.strip()
                            row_data['projected_april'] = self.convert_to_int(proj_april) if proj_april else 0
                            row_data['generated_april'] = self.convert_to_int(gen_april) if gen_april else 0
                        else:
                            row_data['projected_april'] = 0
                            row_data['generated_april'] = 0
                    
                        # 2. For remaining months, set projected from columns and 0 for generated
                        # Start from May (index 1)
                        for i in range(1, len(months)):
                            month = months[i]
                            # For projected, use column 4+i-1 (which is column 4 for May, 5 for June, etc.)
                            col_idx = 4 + (i-1)
                            if col_idx < len(cells):
                                proj_value = cells[col_idx].text.strip()
                                row_data[f'projected_{month}'] = self.convert_to_int(proj_value) if proj_value else 0
                            else:
                                row_data[f'projected_{month}'] = 0
                        
                            # Set generated to 0 for all months except April
                            row_data[f'generated_{month}'] = 0
                    else:
                        # Standard processing for other years with all months
                        for i, month in enumerate(months):
                            # Calculate indices for this month's projected and generated columns
                            proj_idx = 2 + (i * 2)  # Projected column
                            gen_idx = 3 + (i * 2)   # Generated column
                        
                            # Make sure we don't exceed the number of cells
                            if proj_idx < len(cells):
                                proj_text = cells[proj_idx].text.strip()
                                row_data[f'projected_{month}'] = self.convert_to_int(proj_text) if proj_text else 0
                            else:
                                row_data[f'projected_{month}'] = 0
                            
                            if gen_idx < len(cells):
                                gen_text = cells[gen_idx].text.strip()
                                row_data[f'generated_{month}'] = self.convert_to_int(gen_text) if gen_text else 0
                            else:
                                row_data[f'generated_{month}'] = 0
                
                    # Add the row data to our results
                    data.append(row_data)
                
                    # Log first row for debugging
                    if row_idx == skip_rows:
                        debug_info = {k: v for k, v in row_data.items() if k in ['district', 'projected_april', 'generated_april', 'projected_may', 'generated_may']}
                        self.logger.info(f"Sample data row: {debug_info}")
                
                except Exception as e:
                    self.logger.error(f"Error processing row {row_idx}: {e}")
                    self.logger.error(traceback.format_exc())
                    # Continue with next row
        
            self.logger.info(f"Extracted {len(data)} rows of data")
        
            # Debug log to check the data
            if data and is_year_2025_2026:
                sample = data[0]
                self.logger.info(f"First row for 2025-2026: April projected={sample.get('projected_april')}, generated={sample.get('generated_april')}")
                self.logger.info(f"First row for 2025-2026: May projected={sample.get('projected_may')}, generated={sample.get('generated_may')}")
            
            return data
    
        except Exception as e:
            self.logger.error(f"Error extracting table data: {str(e)}")
            self.logger.error(traceback.format_exc())
            return [] 
    
    # def extract_table_data(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
    #     """
    # Extract data from the table on the page, handling edge cases for different year structures

    # Args:
    #     category: The category value to add to each row
    
    # Returns:
    #     List of dictionaries with extracted data
    # """
    #     try:
    #         # Find the table
    #         table = self.driver.find_element(By.ID, "t1")

    #         # Get table rows
    #         rows = table.find_elements(By.TAG_NAME, 'tr')
    #         total_rows = len(rows)
    #         self.logger.info(f"Found {total_rows} rows in the table")

    #         # Skip the first 4 header rows
    #         skip_rows = self.scraper_config.get('skip_rows', 4)
        
    #         # Check if this is the special case for 2025-2026 with limited columns
    #         is_partial_year = self.financial_year == "2025-2026"
    #         if is_partial_year:
    #             self.logger.info(f"Handling special case for year {self.financial_year} with partial data")
            
    #             # Analyze the header rows to confirm structure
    #             if total_rows > 2:
    #                 header_text = rows[2].text.lower() if len(rows) > 2 else ""
    #                 if "april" in header_text and "may" not in header_text:
    #                     self.logger.info("Confirmed partial year structure with only April data")
    #                     is_partial_year = True
    #                 else:
    #                     is_partial_year = False
        
    #         # Extract data from rows
    #         data = []
    #         for row_idx, row in enumerate(rows):
    #             # Skip header rows
    #             if row_idx < skip_rows:
    #                 continue
            
    #             # Get cells in this row
    #             cells = row.find_elements(By.TAG_NAME, "td")    
            
    #             # Skip rows with insufficient cells
    #             if len(cells) < 2:  # At least need sr_no and district
    #                 continue
                
    #             try:
    #                 # Create row data
    #                 row_data = {
    #                 'financial_year': self.financial_year
    #                 }
                
    #                 # Add category if provided
    #                 if category:
    #                     row_data['category'] = category
                
    #                 # Try to get district and sr_no
    #                 sr_no_text = cells[0].text.strip()
    #                 try:
    #                     sr_no = int(sr_no_text)
    #                     row_data['sr_no'] = sr_no
    #                 except (ValueError, TypeError):
    #                     # If can't convert to int, this might be a header or footer row
    #                     if 'total' in sr_no_text.lower() or sr_no_text.lower() == 's.no':
    #                         continue
                
    #                 # Second cell should be district name
    #                 district = cells[1].text.strip()
    #                 if not district:
    #                     continue
    #                 row_data['district'] = district
                    
    #                 # Define months list
    #                 months = ['april', 'may', 'june', 'july', 'aug', 'sep', 'oct', 'nov', 'dec', 'jan', 'feb', 'mar']
                
    #                 if is_partial_year:
    #                 # For 2025-2026: Special handling
    #                 # 1. April has both projected and generated values
    #                 # 2. Other months have only projected values, with generated set to zero
                    
    #                     for i, month in enumerate(months):
    #                         if i == 0:  # April (first month)
    #                             # For April, extract both projected and generated
    #                             if len(cells) > 3:
    #                                 proj_text = cells[2].text.strip()
    #                                 gen_text = cells[3].text.strip()
                                
    #                                 row_data[f'projected_{month}'] = self.convert_to_int(proj_text) if proj_text else 0
    #                                 row_data[f'generated_{month}'] = self.convert_to_int(gen_text) if gen_text else 0
    #                             else:
    #                                 row_data[f'projected_{month}'] = 0
    #                                 row_data[f'generated_{month}'] = 0
    #                         else:
    #                         # For other months, assume they have projected values only
    #                         # The column index would be 4 + (i-1) for projected, since after April's 2 columns
    #                             proj_idx = 4 + (i-1)
    #                             if proj_idx < len(cells):
    #                                 proj_text = cells[proj_idx].text.strip()
    #                                 row_data[f'projected_{month}'] = self.convert_to_int(proj_text) if proj_text else 0
    #                             else:
    #                                 row_data[f'projected_{month}'] = 0
                                
    #                             # For generated values, set to zero
    #                             row_data[f'generated_{month}'] = 0
    #                 else:
    #                     # Standard processing for other years with all months
    #                     for i, month in enumerate(months):
    #                         # Calculate indices for this month's projected and generated columns
    #                         proj_idx = 2 + (i * 2)  # Projected column
    #                         gen_idx = 3 + (i * 2)   # Generated column
                        
    #                         # Make sure we don't exceed the number of cells
    #                         if proj_idx < len(cells) and gen_idx < len(cells):
    #                             proj_text = cells[proj_idx].text.strip()
    #                             gen_text = cells[gen_idx].text.strip()
                            
    #                             # Convert to integers, using 0 for empty values
    #                             row_data[f'projected_{month}'] = self.convert_to_int(proj_text) if proj_text else 0
    #                             row_data[f'generated_{month}'] = self.convert_to_int(gen_text) if gen_text else 0
    #                         else:
    #                             # If we don't have enough columns, set to zero
    #                             row_data[f'projected_{month}'] = 0
    #                             row_data[f'generated_{month}'] = 0
                
    #                 # Add the row data to our results
    #                 data.append(row_data)
                
    #             except Exception as e:
    #                 self.logger.error(f"Error processing row {row_idx}: {e}")
    #                 self.logger.error(traceback.format_exc())
    #                 # Continue with next row
        
    #         self.logger.info(f"Extracted {len(data)} rows of data")
    #         return data
    
    #     except Exception as e:
    #         self.logger.error(f"Error extracting table data: {str(e)}")
    #         self.logger.error(traceback.format_exc())
    #         return []
    
    
    # def extract_table_data(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
    #     """
    #     Extract data from the table on the page

    #     Args:
    #         category: The category value to add to each row
        
    #     Returns:
    #         List of dictionaries with extracted data
    #     """
    #     try:
    #         # Find the table
    #         table = self.driver.find_element(By.ID, "t1")

    #         # Get table rows
    #         rows = table.find_elements(By.TAG_NAME, 'tr')
    #         total_rows = len(rows)
    #         self.logger.info(f"Found {total_rows} rows in the table")

    #         # Skip the first 3 header rows
    #         skip_rows = self.scraper_config.get('skip_rows', 4)
            
    #         # Extract data from rows
    #         data = []
    #         for row_idx, row in enumerate(rows):
    #             # Skip header rows
    #             if row_idx < skip_rows:
    #                 continue
                
    #             # Get cells in this row
    #             cells = row.find_elements(By.TAG_NAME, "td")    
                
    #             # Skip rows with insufficient cells
    #             if len(cells) < 2:  # At least need sr_no and district
    #                 continue
                    
    #             try:
    #                 # Create row data
    #                 row_data = {
    #                     'financial_year': self.financial_year
                        
    #                 }
                    
    #                 # Add category if provided
    #                 if category:
    #                     row_data['category'] = category
                    
    #                 # Try to get district and sr_no
    #                 sr_no_text = cells[0].text.strip()
    #                 try:
    #                     sr_no = int(sr_no_text)
    #                     row_data['sr_no'] = sr_no
    #                 except (ValueError, TypeError):
    #                     # If can't convert to int, this might be a header or footer row
    #                     if 'total' in sr_no_text.lower():
    #                         continue
                    
    #                 # Second cell should be district name
    #                 district = cells[1].text.strip()
    #                 if not district:
    #                     continue
    #                 row_data['district'] = district
                        
    #                 # Now process the month columns
    #                 # The table has 12 months, each with 2 columns: Projected and Generated
    #                 months = ['april', 'may', 'june', 'july', 'aug', 'sep', 'oct', 'nov', 'dec', 'jan', 'feb', 'mar']
                    
    #                 for i, month in enumerate(months):
    #                     # Calculate indices for this month's projected and generated columns
    #                     proj_idx = 2 + (i * 2)  # Projected column
    #                     gen_idx = 3 + (i * 2)   # Generated column
                        
    #                     # Make sure we don't exceed the number of cells
    #                     if proj_idx < len(cells) and gen_idx < len(cells):
    #                         proj_text = cells[proj_idx].text.strip()
    #                         gen_text = cells[gen_idx].text.strip()
                            
    #                         # Convert to integers, using 0 for empty values
    #                         row_data[f'projected_{month}'] = self.convert_to_int(proj_text) if proj_text else 0
    #                         row_data[f'generated_{month}'] = self.convert_to_int(gen_text) if gen_text else 0
                    
    #                 # Add the row data to our results
    #                 data.append(row_data)
                    
    #             except Exception as e:
    #                 self.logger.error(f"Error processing row {row_idx}: {e}")
    #                 self.logger.error(traceback.format_exc())
    #                 # Continue with next row
            
    #         self.logger.info(f"Extracted {len(data)} rows of data")
    #         return data
        
    #     except Exception as e:
    #         self.logger.error(f"Error extracting table data: {str(e)}")
    #         self.logger.error(traceback.format_exc())
    #         return []

    def check_data_exists(self) -> bool:
        """
        Check if data for this financial year already exists in the database
        
        Returns:
            bool: True if data exists, False otherwise
        """
        try:
            query = f"SELECT COUNT(*) as count FROM {self.table_name} WHERE financial_year = %s"
            result = self.db.fetch_one(query, [self.financial_year])
            return result and result.get('count', 0) > 0
        except Exception as e:
            self.logger.error(f"Error checking if data exists: {str(e)}")
            return False
    
    def create_table_from_schema(self) -> bool:
        """
        Create table using schema from configuration
        
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            if not self.schema:
                self.logger.error("No schema defined in configuration")
                return False
            
            # Execute the schema SQL to create table
            self.db.execute_query(self.schema)
            self.logger.info(f"Successfully created/verified table {self.table_name}")
            return True
            
        except Exception as e:
            self.logger.error(f"Error creating/verifying table: {str(e)}")
            self.logger.error(traceback.format_exc())
            return False
    
    def save_data(self, data: List[Dict[str, Any]]) -> bool:
        """
        Save scraped data to database
        
        Args:
            data: List of dictionaries with extracted data
        
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            if not data:
                self.logger.warning("No data to save")
                return False

            # Determine key columns for upsert operation
            key_columns = ['financial_year', 'district', 'category']
            
            # Filter out key columns that aren't in the data
            key_columns = [col for col in key_columns if col in data[0]]
            
            if not key_columns:
                key_columns = ['financial_year', 'district']  # Fallback
                key_columns = [col for col in key_columns if col in data[0]]
                
                if not key_columns:
                    self.logger.error("No valid key columns found for upsert operation")
                    return False
            
            # Get all columns from the data
            columns = list(data[0].keys())
            
            # Debug information
            self.logger.info(f"Saving data with key columns: {key_columns}")
            self.logger.info(f"Total columns: {len(columns)}")
            
            # Create the SQL for the column list
            column_list = ', '.join(f'"{col}"' for col in columns)
            
            # Create the update part (what to update when there's a conflict)
            update_columns = [col for col in columns if col not in key_columns]
            
            if not update_columns:
                self.logger.error("No update columns found for upsert operation")
                return False
                
            update_list = ', '.join(f'"{col}" = EXCLUDED."{col}"' for col in update_columns)
            
            # Construct the base query without the VALUES part
            query = f"""
                INSERT INTO {self.table_name} ({column_list})
                VALUES %s
                ON CONFLICT ({', '.join(f'"{col}"' for col in key_columns)})
                DO UPDATE SET {update_list}
            """
            
            # Prepare values for all records
            batch_values = [
                [row.get(col) for col in columns]
                for row in data
            ]
            
            # Execute batch upsert using execute_values
            with self.db.get_cursor() as cursor:
                from psycopg2.extras import execute_values
                execute_values(cursor, query, batch_values)
                
            self.logger.info(f"Successfully upserted {len(data)} records into {self.table_name}")
            return True

        except Exception as e:
            self.logger.error(f"Error saving data: {str(e)}")
            self.logger.error(traceback.format_exc())
            
            # Additional diagnostic information
            if 'data' in locals() and data and len(data) > 0:
                self.logger.error(f"Sample data row: {data[0]}")
                
            return False