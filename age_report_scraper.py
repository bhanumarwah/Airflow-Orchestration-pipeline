from base_scraper import BaseScraper
import logging
from typing import Dict, Any, List, Optional
import pandas as pd
import time
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager
from selenium.webdriver.chrome.options import Options
from config import SCRAPER_CONFIG
from database import Database
import traceback
from datetime import datetime
from urllib.parse import parse_qs, urlparse
import json

logger = logging.getLogger(__name__)

class AgeReportScraper(BaseScraper):
    """
    Specialized scraper for NREGA Age Report that requires Selenium
    for dynamic form interaction with radio buttons
    """
    
    def __init__(self, report_config: Dict[str, Any]):
        # Initialize base class
        super().__init__(report_config)
        
        # Extract config from master table
        self.report_id = report_config['id']
        self.report_name = report_config['Report_name']
        self.report_url = report_config['Report_url']
        self.url = self.report_url
        self.level = report_config.get('Level', 'BLOCK').upper()
        self.table_name = report_config['table_name']
        self.schema = report_config['Schema']
        
        # Parse scraper config JSON
        config_json = report_config.get('scraper_config') or report_config.get('html_parser')
        if isinstance(config_json, str):
            self.scraper_config = json.loads(config_json)
        else:
            self.scraper_config = config_json or {}
            
        # Extract specific configurations
        self.column_mappings = self.scraper_config.get('column_mappings', {})
        self.table_identifier = self.scraper_config.get('table_identifier', {})
        self.skip_rows = self.scraper_config.get('skip_rows', 4)  # Skip header rows for age report
        self.radio_button_value = self.scraper_config.get('radio_button_value', 'In Numbers')  # Radio button to select
        
        self.db = Database()
        self.driver = None
        
        self.logger.info(f"Initialized Age Report scraper for report {self.report_id}: {self.report_name}")

    def _setup_selenium_driver(self) -> bool:
        """Setup Selenium Chrome driver with appropriate options"""
        try:
            options = Options()
            options.add_argument("--log-level=3")
            options.add_argument("--headless")  # Run in headless mode for production
            options.add_argument("--no-sandbox")
            options.add_argument("--disable-dev-shm-usage")
            options.add_argument("--disable-gpu")
            options.page_load_strategy = 'eager'
            
            service = Service(ChromeDriverManager().install())
            self.driver = webdriver.Chrome(service=service, options=options)
            self.driver.maximize_window()
            
            self.logger.info("Selenium driver setup successfully")
            return True
            
        except Exception as e:
            self.logger.error(f"Failed to setup Selenium driver: {e}")
            return False

    def _cleanup_driver(self):
        """Clean up Selenium driver"""
        try:
            if self.driver:
                self.driver.quit()
                self.driver = None
                self.logger.info("Selenium driver cleaned up")
        except Exception as e:
            self.logger.error(f"Error cleaning up driver: {e}")

    def scrape_data(self) -> bool:
        """Main scraping method for age report - supports district, block, and panchayat levels"""
        total_records = 0
        
        try:
            self.logger.info(f"Starting age report scraping for report {self.report_id}")
            
            # Create table if it doesn't exist
            if not self.create_table_from_schema():
                self.logger.error("Failed to create table")
                return False

            # Setup Selenium driver
            if not self._setup_selenium_driver():
                return False

            try:
                # For district level, scrape directly from the URL
                if self.level == 'DISTRICT':
                    self.logger.info("Processing DISTRICT level data")
                    data = self._scrape_numbers_data()
                    if data:
                        if self.save_data(data):
                            total_records = len(data)
                            self.logger.info(f"Successfully saved {len(data)} district records")
                        else:
                            self.logger.error("Failed to save district data")
                            return False
                    return total_records > 0

                # Get initial page for block/panchayat levels
                self.logger.info(f"Fetching initial page from {self.url}")
                self.driver.get(self.url)
                
                # Wait for page to load
                WebDriverWait(self.driver, 30).until(
                    EC.presence_of_element_located((By.TAG_NAME, "body"))
                )
                
                # Get district URLs from the main page
                district_urls = self._get_district_urls_selenium()
                self.logger.info(f"Found {len(district_urls)} districts")

                # Process based on level
                if self.level == 'BLOCK':
                    self.logger.info("Processing BLOCK level data")
                    total_records = self._process_block_level_selenium(district_urls)
                elif self.level == 'PANCHAYAT':
                    self.logger.info("Processing PANCHAYAT level data")
                    total_records = self._process_panchayat_level_selenium(district_urls)
                else:
                    self.logger.error(f"Unsupported level: {self.level}")
                    return False

                self.logger.info(f"Age report scraping completed. Total records: {total_records}")
                return total_records > 0

            finally:
                # Always cleanup driver
                self._cleanup_driver()

        except Exception as e:
            self.logger.error(f"Error in age report scraping: {str(e)}")
            self.logger.error(traceback.format_exc())
            self._cleanup_driver()
            return False

    def _get_district_urls_selenium(self) -> List[Dict[str, str]]:
        """Extract district URLs from the main page using Selenium"""
        try:
            district_urls = []
            
            # Find district links - pattern similar to NREGAScraper
            district_links = self.driver.find_elements(By.XPATH, "//a[contains(@href, 'district_code=')]")
            
            self.logger.info(f"Found {len(district_links)} potential district links")
            
            for link in district_links:
                try:
                    href = link.get_attribute('href')
                    name = link.text.strip()
                    
                    if href and name:
                        district_urls.append({
                            'name': name,
                            'url': href
                        })
                        self.logger.debug(f"Added district: {name} - {href}")
                except Exception as e:
                    self.logger.debug(f"Error processing district link: {e}")
                    continue
            
            return district_urls
            
        except Exception as e:
            self.logger.error(f"Error extracting district URLs: {str(e)}")
            return []

    def _get_block_urls_selenium(self, district_url: str) -> List[Dict[str, str]]:
        """Extract block URLs from district page using Selenium"""
        try:
            block_urls = []
            
            # Navigate to district page
            self.driver.get(district_url)
            WebDriverWait(self.driver, 30).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            # Find block links
            block_links = self.driver.find_elements(By.XPATH, "//a[contains(@href, 'block_code=')]")
            
            self.logger.info(f"Found {len(block_links)} potential block links")
            
            for link in block_links:
                try:
                    href = link.get_attribute('href')
                    name = link.text.strip()
                    
                    if href and name:
                        block_urls.append({
                            'name': name,
                            'url': href
                        })
                        self.logger.debug(f"Added block: {name} - {href}")
                except Exception as e:
                    self.logger.debug(f"Error processing block link: {e}")
                    continue
            
            return block_urls
            
        except Exception as e:
            self.logger.error(f"Error extracting block URLs from {district_url}: {str(e)}")
            return []

    def _process_block_level_selenium(self, district_urls: List[Dict[str, str]]) -> int:
        """Process data for block level using Selenium"""
        try:
            total_blocks = 0
            
            for district in district_urls:
                try:
                    district_url = district['url']
                    district_name = district['name']
                    self.logger.info(f"Processing district: {district_name}")

                    # Navigate to district page
                    self.driver.get(district_url)
                    WebDriverWait(self.driver, 30).until(
                        EC.presence_of_element_located((By.TAG_NAME, "body"))
                    )

                    # Extract block data from district page (blocks are shown as table rows)
                    block_data = self._scrape_numbers_data_from_current_page(district_url)
                    if block_data:
                        total_blocks += len(block_data)
                        self.logger.info(f"Saving {len(block_data)} blocks for district {district_name}")
                        if not self.save_data(block_data):
                            self.logger.error(f"Failed to save data for district {district_name}")
                            continue

                    # Add delay between districts
                    time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])

                except Exception as e:
                    self.logger.error(f"Error processing district {district_name}: {str(e)}")
                    continue

            return total_blocks

        except Exception as e:
            self.logger.error(f"Error in _process_block_level_selenium: {str(e)}")
            return 0

    def _process_panchayat_level_selenium(self, district_urls: List[Dict[str, str]]) -> int:
        """Process data for panchayat level using Selenium"""
        try:
            total_panchayats = 0
            
            for district in district_urls:
                try:
                    district_url = district['url']
                    district_name = district['name']
                    self.logger.info(f"Processing district: {district_name}")

                    # Get block URLs from district page
                    block_urls = self._get_block_urls_selenium(district_url)
                    self.logger.info(f"Found {len(block_urls)} blocks for district {district_name}")

                    # Process each block to get panchayats
                    for block in block_urls:
                        try:
                            block_url = block['url']
                            block_name = block['name']
                            self.logger.info(f"Processing block: {block_name}")
                            
                            # Navigate to block page
                            self.driver.get(block_url)
                            WebDriverWait(self.driver, 30).until(
                                EC.presence_of_element_located((By.TAG_NAME, "body"))
                            )
                            
                            # Extract panchayat data from block page
                            panchayat_data = self._scrape_numbers_data_from_current_page(block_url)
                            if panchayat_data:
                                total_panchayats += len(panchayat_data)
                                if not self.save_data(panchayat_data):
                                    self.logger.error(f"Failed to save data for block {block_name}")
                                    continue
                                
                                self.logger.info(f"Processed {len(panchayat_data)} panchayats for block {block_name}")
                            
                            # Add delay between blocks
                            time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                            
                        except Exception as e:
                            self.logger.error(f"Error processing block {block_name}: {e}")
                            continue

                    # Add delay between districts
                    time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])

                except Exception as e:
                    self.logger.error(f"Error processing district {district_name}: {e}")
                    continue

            return total_panchayats

        except Exception as e:
            self.logger.error(f"Error in _process_panchayat_level_selenium: {e}")
            return 0
    def _scrape_numbers_data(self) -> List[Dict[str, Any]]:
        """Scrape data after selecting 'In Numbers' radio button for district level"""
        try:
            # Load the page
            self.logger.info(f"Loading page: {self.url}")
            self.driver.get(self.url)
            
            # Wait for radio buttons to be present
            WebDriverWait(self.driver, 180).until(
                EC.presence_of_element_located((By.NAME, "ctl00$ContentPlaceHolder1$RadioButtonList1"))
            )
            
            # Select "In Numbers" radio button and extract data
            if self._select_in_numbers_radio():
                return self._scrape_numbers_data_from_current_page(self.url)
            else:
                self.logger.error("Failed to select 'In Numbers' radio button")
                return []

        except Exception as e:
            self.logger.error(f"Error scraping numbers data: {str(e)}")
            self.logger.error(traceback.format_exc())
            return []

    def _scrape_numbers_data_from_current_page(self, current_url: str) -> List[Dict[str, Any]]:
        """Extract data from current page after ensuring 'In Numbers' is selected"""
        try:
            # For non-district levels, we need to select the radio button first
            if self.level != 'DISTRICT':
                if not self._select_in_numbers_radio():
                    self.logger.error("Failed to select 'In Numbers' radio button")
                    return []
            
            # Wait for data to load
            time.sleep(3)
            
            # Extract data from the table
            return self._extract_table_data_selenium_from_url(current_url)

        except Exception as e:
            self.logger.error(f"Error scraping data from current page: {str(e)}")
            return []

    def _select_in_numbers_radio(self) -> bool:
        """Select the 'In Numbers' radio button"""
        try:
            # Get all radio buttons
            radio_buttons = self.driver.find_elements(By.NAME, "ctl00$ContentPlaceHolder1$RadioButtonList1")
            self.logger.info(f"Found {len(radio_buttons)} radio buttons")
            
            # Find and click the "In Numbers" radio button
            button_found = False
            for button in radio_buttons:
                # Get the button's ID to find associated label
                button_id = button.get_attribute("id")
                button_value = button.get_attribute("value")
                
                self.logger.debug(f"Checking radio button - ID: {button_id}, Value: {button_value}")
                
                # Look for the associated label
                if button_id:
                    try:
                        # Find label associated with this radio button
                        label = self.driver.find_element(By.CSS_SELECTOR, f"label[for='{button_id}']")
                        label_text = label.text.strip().lower()
                        self.logger.info(f"Found label for button {button_id}: '{label_text}'")
                        
                        # Check if this is the "In Numbers" option
                        if 'number' in label_text or 'in numbers' in label_text:
                            button.click()
                            self.logger.info(f"Clicked 'In Numbers' radio button with ID: {button_id}")
                            button_found = True
                            break
                            
                    except Exception as e:
                        self.logger.debug(f"Could not find label for button {button_id}: {e}")
                        continue
            
            # If not found by label, try by value pattern (often the second radio button is "In Numbers")
            if not button_found and len(radio_buttons) >= 2:
                # Try the second radio button (index 1)
                try:
                    radio_buttons[1].click()
                    self.logger.info("Clicked second radio button (assuming it's 'In Numbers')")
                    button_found = True
                except Exception as e:
                    self.logger.error(f"Failed to click second radio button: {e}")
            
            if not button_found:
                self.logger.error("Could not find and click 'In Numbers' radio button")
                return False
            
            # Wait for data to load after clicking the radio button
            time.sleep(3)
            return True
            
        except Exception as e:
            self.logger.error(f"Error selecting 'In Numbers' radio button: {str(e)}")
            return False

    def _extract_table_data_selenium_from_url(self, url: str) -> List[Dict[str, Any]]:
        """Extract data from the table using Selenium"""
        try:
            # Find tables on the page
            tables = self.driver.find_elements(By.TAG_NAME, "table")
            self.logger.info(f"Found {len(tables)} tables")
            
            if len(tables) < 5:
                self.logger.error(f"Expected at least 5 tables, but found only {len(tables)}")
                return []
            
            # Use the 5th table (index 4) as per your original code
            target_table = tables[4]
            
            # Extract all rows except the first 4 (headers) and skip 'Total' rows
            data = []
            rows = target_table.find_elements(By.TAG_NAME, "tr")[self.skip_rows:]
            
            self.logger.info(f"Processing {len(rows)} data rows")
            
            # Extract financial year and location info from URL
            parsed_url = urlparse(url)
            params = parse_qs(parsed_url.query)
            financial_year = params.get('fin_year', [''])[0]
            
            if not financial_year:
                # Fallback to current financial year
                current_date = datetime.now()
                if current_date.month <= 3:
                    financial_year = f"{current_date.year-1}-{current_date.year}"
                else:
                    financial_year = f"{current_date.year}-{current_date.year+1}"
            
            for row_idx, row in enumerate(rows):
                try:
                    # Skip rows containing 'Total'
                    if "Total" in row.text:
                        continue
                    
                    cells = row.find_elements(By.TAG_NAME, "td")
                    if len(cells) < len(self.column_mappings):
                        self.logger.debug(f"Row {row_idx} has {len(cells)} cells, expected {len(self.column_mappings)}")
                        continue
                    
                    # Initialize row data with URL parameters based on level
                    if self.level == 'DISTRICT':
                        row_data = {
                            'state_name': params.get('state_name', [''])[0],
                            'state_code': params.get('state_code', [''])[0],
                            'financial_year': financial_year,
                            'created_at': datetime.now()
                        }
                    elif self.level == 'BLOCK':
                        row_data = {
                            'state_name': params.get('state_name', [''])[0],
                            'state_code': params.get('state_code', [''])[0],
                            'district_name': params.get('district_name', [''])[0],
                            'district_code': params.get('district_code', [''])[0],
                            'financial_year': financial_year,
                            'created_at': datetime.now()
                        }
                    else:  # PANCHAYAT level
                        row_data = {
                            'state_name': params.get('state_name', [''])[0],
                            'state_code': params.get('state_code', [''])[0],
                            'district_name': params.get('district_name', [''])[0],
                            'district_code': params.get('district_code', [''])[0],
                            'block_name': params.get('block_name', [''])[0],
                            'block_code': params.get('block_code', [''])[0],
                            'financial_year': financial_year,
                            'created_at': datetime.now()
                        }
                    
                    # Extract data from cells based on column mappings
                    # The second column (index 1) contains different data based on level:
                    # - District level: district_name
                    # - Block level: block_name  
                    # - Panchayat level: panchayat_name
                    for col_idx, cell in enumerate(cells):
                        str_idx = str(col_idx)
                        if str_idx in self.column_mappings:
                            col_config = self.column_mappings[str_idx]
                            col_name = col_config.get('name')
                            col_type = col_config.get('type', 'string')
                            
                            value = cell.text.strip()
                            
                            # Convert based on type
                            if col_type == 'integer':
                                value = self.convert_to_int(value)
                            elif col_type == 'float':
                                value = self.convert_to_float(value)
                            
                            # Special handling for the name column (index 1) based on level
                            if col_idx == 1:  # Second column contains the name
                                if self.level == 'DISTRICT':
                                    row_data['district_name'] = value
                                elif self.level == 'BLOCK':
                                    row_data['block_name'] = value
                                elif self.level == 'PANCHAYAT':
                                    row_data['panchayat_name'] = value
                            else:
                                # For other columns, use the mapping as defined
                                row_data[col_name] = value
                    
                    data.append(row_data)
                    
                except Exception as e:
                    self.logger.error(f"Error processing row {row_idx}: {e}")
                    continue
            
            self.logger.info(f"Successfully extracted {len(data)} rows of data")
            return data

        except Exception as e:
            self.logger.error(f"Error extracting table data: {str(e)}")
            self.logger.error(traceback.format_exc())
            return []

    def save_data(self, data: List[Dict[str, Any]]) -> bool:
        """Save scraped data to database"""
        try:
            if not data:
                self.logger.warning("No data to save")
                return False

            # Use the database's insert_data method
            return self.db.insert_data(self.table_name, data)

        except Exception as e:
            self.logger.error(f"Error saving data: {str(e)}")
            self.logger.error(traceback.format_exc())
            return False

    def create_table_from_schema(self) -> bool:
        """Create table using schema from configuration with validation"""
        try:
            if not self.schema:
                self.logger.error("No schema defined in configuration")
                return False

            # First, execute the schema to create/ensure table exists
            self.db.execute_query(self.schema)
            self.logger.info(f"Executed schema for table {self.table_name}")
            
            # Validate that all required columns exist
            return self._validate_table_schema()

        except Exception as e:
            self.logger.error(f"Error creating table: {str(e)}")
            return False

    def _validate_table_schema(self) -> bool:
        """Validate that the table has all required columns"""
        try:
            # Get current table columns
            query = """
                SELECT column_name, data_type 
                FROM information_schema.columns 
                WHERE table_name = %s 
                ORDER BY ordinal_position
            """
            
            existing_columns = self.db.fetch_all(query, (self.table_name,))
            existing_column_names = {col['column_name'] for col in existing_columns}
            
            self.logger.info(f"Existing columns in {self.table_name}: {existing_column_names}")
            
            # Required columns based on column mappings
            required_columns = set()
            for col_config in self.column_mappings.values():
                required_columns.add(col_config['name'])
            
            # Add standard columns
            standard_columns = {'state_name', 'state_code', 'financial_year', 'created_at'}
            required_columns.update(standard_columns)
            
            self.logger.info(f"Required columns: {required_columns}")
            
            # Check for missing columns
            missing_columns = required_columns - existing_column_names
            
            if missing_columns:
                self.logger.error(f"Missing columns in table {self.table_name}: {missing_columns}")
                return self._add_missing_columns(missing_columns)
            else:
                self.logger.info("All required columns exist in the table")
                return True

        except Exception as e:
            self.logger.error(f"Error validating table schema: {str(e)}")
            return False

    def _add_missing_columns(self, missing_columns: set) -> bool:
        """Add missing columns to the table"""
        try:
            # Define column types for missing columns
            column_types = {
                'sr_no': 'INTEGER',
                'district_name': 'VARCHAR(100)',
                'district_code': 'VARCHAR(10)',
                'state_name': 'VARCHAR(100)',
                'state_code': 'VARCHAR(10)',
                'financial_year': 'VARCHAR(20)',
                'created_at': 'TIMESTAMP DEFAULT CURRENT_TIMESTAMP'
            }
            
            # Add age-related columns
            age_columns = [
                'age_18_30_registered', 'age_18_30_employed',
                'age_31_40_registered', 'age_31_40_employed', 
                'age_41_50_registered', 'age_41_50_employed',
                'age_51_60_registered', 'age_51_60_employed',
                'age_61_80_registered', 'age_61_80_employed',
                'age_80plus_registered', 'age_80plus_employed'
            ]
            
            for col in age_columns:
                column_types[col] = 'INTEGER DEFAULT 0'
            
            # Add missing columns
            for column in missing_columns:
                if column in column_types:
                    alter_query = f'ALTER TABLE {self.table_name} ADD COLUMN "{column}" {column_types[column]}'
                    self.db.execute_query(alter_query)
                    self.logger.info(f"Added column {column} to table {self.table_name}")
                else:
                    self.logger.warning(f"Unknown column type for {column}, adding as VARCHAR(255)")
                    alter_query = f'ALTER TABLE {self.table_name} ADD COLUMN "{column}" VARCHAR(255)'
                    self.db.execute_query(alter_query)
            
            return True

        except Exception as e:
            self.logger.error(f"Error adding missing columns: {str(e)}")
            return False

    def get_available_radio_options(self) -> List[str]:
        """Get list of available radio button options"""
        try:
            if not self._setup_selenium_driver():
                return []

            try:
                # Load the page
                self.driver.get(self.url)
                
                # Wait for radio buttons to be present
                WebDriverWait(self.driver, 180).until(
                    EC.presence_of_element_located((By.NAME, "ctl00$ContentPlaceHolder1$RadioButtonList1"))
                )
                
                # Get all radio buttons
                radio_buttons = self.driver.find_elements(By.NAME, "ctl00$ContentPlaceHolder1$RadioButtonList1")
                
                options = []
                for button in radio_buttons:
                    button_id = button.get_attribute("id")
                    button_value = button.get_attribute("value")
                    
                    # Try to get the label text
                    label_text = "Unknown"
                    if button_id:
                        try:
                            label = self.driver.find_element(By.CSS_SELECTOR, f"label[for='{button_id}']")
                            label_text = label.text.strip()
                        except:
                            pass
                    
                    options.append(f"Value: {button_value}, Label: {label_text}")
                
                self.logger.info(f"Found {len(options)} radio button options: {options}")
                return options

            finally:
                self._cleanup_driver()

        except Exception as e:
            self.logger.error(f"Error getting available radio options: {e}")
            self._cleanup_driver()
            return []