import time
import pandas as pd
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.options import Options
from selenium.common.exceptions import TimeoutException, NoSuchElementException
import logging
from database import Database
from config import DB_CONFIG, SCRAPER_STATUS, get_financial_year

# Set up logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

class NREGAScraper:
    def __init__(self, headless=False):
        """Initialize the scraper with Chrome options"""
        self.headless = headless
        self.options = None
        self.driver = None
        self.wait = None
        
        # Database connection using your Database class
        self.db = Database()
        self.table_name = "work_status_cnwcw_2025_26"
        self.report_name = "Work Status Report Consolidated New Work Category Wise"
        self.financial_year = get_financial_year()
        
    def create_table_if_not_exists(self):
        """Create the NREGA table if it doesn't exist using schema from nrega_report_records"""
        try:
            logger.info(f"Checking if table '{self.table_name}' exists...")
            
            # First check if table exists
            check_table_query = """
            SELECT EXISTS (
                SELECT FROM information_schema.tables 
                WHERE table_name = %s
            );
            """
            
            table_exists = self.db.fetch_one(check_table_query, (self.table_name,))
            
            if table_exists and table_exists.get('exists'):
                logger.info(f"Table '{self.table_name}' already exists")
                return True
            
            # Table doesn't exist, get schema from nrega_report_records
            logger.info(f"Table '{self.table_name}' doesn't exist. Getting schema from nrega_report_records...")
            
            schema_query = """
            SELECT "Schema" FROM nrega_report_records 
            WHERE "Report_name" = %s
            """
            
            schema_result = self.db.fetch_one(schema_query, (self.report_name,))
            
            if not schema_result or not schema_result.get('Schema'):
                logger.error(f"No schema found for report name: {self.report_name}")
                return False
            
            # Execute the schema to create the table
            create_table_query = schema_result['Schema']
            logger.info("Creating table using schema from nrega_report_records...")
            
            success = self.db.execute_query(create_table_query)
            if success:
                logger.info(f"Successfully created table '{self.table_name}' using database schema")
                
                # Create additional indexes for better performance
                indexes_query = f"""
                CREATE INDEX IF NOT EXISTS idx_{self.table_name}_state_code ON "{self.table_name}"(state_code);
                CREATE INDEX IF NOT EXISTS idx_{self.table_name}_district_code ON "{self.table_name}"(district_code);
                CREATE INDEX IF NOT EXISTS idx_{self.table_name}_block_code ON "{self.table_name}"(block_code);
                CREATE INDEX IF NOT EXISTS idx_{self.table_name}_panchayat_code ON "{self.table_name}"(panchayat_code);
                CREATE INDEX IF NOT EXISTS idx_{self.table_name}_work_category ON "{self.table_name}"(work_category_name);
                CREATE INDEX IF NOT EXISTS idx_{self.table_name}_financial_year ON "{self.table_name}"(financial_year);
                """
                
                self.db.execute_query(indexes_query)
                logger.info("Created additional performance indexes")
                
                return True
            else:
                logger.error("Failed to create table using database schema")
                return False
                
        except Exception as e:
            logger.error(f"Failed to create database table: {e}")
            return False
    
    def upload_data_to_database(self, data, batch_size=1000):
        """Upload scraped data to PostgreSQL database using your Database class"""
        try:
            if not data:
                logger.warning("No data to upload to database")
                return False
            
            logger.info(f"Uploading {len(data)} rows to database table '{self.table_name}'")
            
            # Process data in batches to avoid memory issues
            total_uploaded = 0
            
            for i in range(0, len(data), batch_size):
                batch = data[i:i + batch_size]
                
                # Use your Database class insert_data method
                success = self.db.insert_data(self.table_name, batch)
                
                if success:
                    total_uploaded += len(batch)
                    logger.info(f"Uploaded batch {i//batch_size + 1}: {len(batch)} rows (Total: {total_uploaded}/{len(data)})")
                else:
                    logger.error(f"Failed to upload batch {i//batch_size + 1}")
                    return False
            
            logger.info(f"Successfully uploaded all {total_uploaded} rows to database")
            return True
            
        except Exception as e:
            logger.error(f"Failed to upload data to database: {e}")
            return False
    
    def setup_driver(self):
        """Initialize the webdriver with improved stability options"""
        try:
            # Enhanced Chrome options for stability
            self.options = Options()
            if self.headless:
                self.options.add_argument("--headless")
            
            # Stability and performance options
            self.options.add_argument("--no-sandbox")
            self.options.add_argument("--disable-dev-shm-usage")
            self.options.add_argument("--disable-blink-features=AutomationControlled")
            self.options.add_argument("--disable-extensions")
            self.options.add_argument("--disable-gpu")
            self.options.add_argument("--disable-web-security")
            self.options.add_argument("--allow-running-insecure-content")
            self.options.add_argument("--disable-features=VizDisplayCompositor")
            self.options.add_argument("--remote-debugging-port=9222")
            
            # Memory and crash prevention
            self.options.add_argument("--max_old_space_size=4096")
            self.options.add_argument("--disable-backgrounding-occluded-windows")
            self.options.add_argument("--disable-renderer-backgrounding")
            
            self.options.add_experimental_option("excludeSwitches", ["enable-automation"])
            self.options.add_experimental_option('useAutomationExtension', False)
            
            # Add user data directory to prevent session conflicts
            import tempfile
            import os
            temp_dir = tempfile.mkdtemp()
            self.options.add_argument(f"--user-data-dir={temp_dir}")
            
            self.driver = webdriver.Chrome(options=self.options)
            self.driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            self.wait = WebDriverWait(self.driver, 20)
            logger.info("WebDriver initialized successfully with enhanced stability options")
        except Exception as e:
            logger.error(f"Failed to initialize WebDriver: {e}")
            raise
    
    def navigate_to_page(self, url):
        """Navigate to the target webpage"""
        try:
            logger.info(f"Navigating to: {url}")
            self.driver.get(url)
            time.sleep(3)  # Allow page to load
            return True
        except Exception as e:
            logger.error(f"Failed to navigate to page: {e}")
            return False
    
    def select_radio_button(self):
        """Select the 'Consolidated New Work Category Wise' radio button"""
        try:
            logger.info("Selecting radio button 'Consolidated New Work Category Wise'")
            radio_button = self.wait.until(
                EC.element_to_be_clickable((By.XPATH, "//input[@type='radio' and @value='CNWCW']"))
            )
            self.driver.execute_script("arguments[0].click();", radio_button)
            time.sleep(2)
            logger.info("Radio button selected successfully")
            return True
        except TimeoutException:
            logger.error("Radio button not found or not clickable")
            return False
    
    def switch_to_iframe(self, iframe_id):
        """Switch to the specified iframe with better error handling"""
        try:
            logger.info(f"Switching to iframe: {iframe_id}")
            
            # First switch back to main content
            self.driver.switch_to.default_content()
            
            # Wait for iframe to be present
            iframe = self.wait.until(EC.presence_of_element_located((By.ID, iframe_id)))
            
            # Wait a bit more to ensure iframe is fully loaded
            time.sleep(2)
            
            self.driver.switch_to.frame(iframe)
            
            # Wait for form elements to be available
            time.sleep(3)
            
            # Verify we can find the form elements
            try:
                form = self.driver.find_element(By.ID, "form1")
                logger.info("Form found successfully in iframe")
            except:
                logger.warning("Form 'form1' not found, but continuing...")
            
            logger.info(f"Successfully switched to iframe: {iframe_id}")
            return True
            
        except TimeoutException:
            logger.error(f"Iframe {iframe_id} not found or timed out")
            return False
        except Exception as e:
            logger.error(f"Error switching to iframe {iframe_id}: {e}")
            return False
    
    def wait_for_dropdown_to_load(self, dropdown_id, timeout=30):
        """Wait for dropdown to load with options"""
        try:
            logger.info(f"Waiting for dropdown {dropdown_id} to load...")
            
            # Wait for dropdown element to be present
            dropdown_element = self.wait.until(EC.presence_of_element_located((By.ID, dropdown_id)))
            
            # Wait for dropdown to have more than just default options
            start_time = time.time()
            while time.time() - start_time < timeout:
                try:
                    dropdown = Select(dropdown_element)
                    options = dropdown.options
                    
                    # Check if we have meaningful options (more than just "Select" type options)
                    valid_options = [opt for opt in options if opt.get_attribute('value') and 
                                   opt.get_attribute('value').upper() not in ['ALL', 'SELECT', '0', '--SELECT--']]
                    
                    if len(valid_options) > 0:
                        logger.info(f"Dropdown {dropdown_id} loaded with {len(valid_options)} valid options")
                        return True
                    
                    time.sleep(2)  # Wait before checking again
                    
                except Exception as e:
                    time.sleep(2)
                    continue
            
            logger.warning(f"Dropdown {dropdown_id} did not load valid options within {timeout} seconds")
            return False
            
        except Exception as e:
            logger.error(f"Error waiting for dropdown {dropdown_id}: {e}")
            return False

    def get_dropdown_options(self, dropdown_id):
        """Get all options from a dropdown, excluding non-specific options like 'ALL'"""
        try:
            # First wait for dropdown to load with options
            if not self.wait_for_dropdown_to_load(dropdown_id):
                logger.error(f"Dropdown {dropdown_id} failed to load")
                return []
            
            dropdown_element = self.driver.find_element(By.ID, dropdown_id)
            dropdown = Select(dropdown_element)
            options = []
            
            for opt in dropdown.options:
                value = opt.get_attribute('value')
                text = opt.text.strip()
                
                # Skip empty values and generic options like 'ALL', 'Select', etc.
                if (value and 
                    value.upper() not in ['ALL', 'SELECT', '0', '--SELECT--', '--ALL--', 'SELECT DISTRICT', 'SELECT BLOCK', 'SELECT PANCHAYAT'] and
                    text.upper() not in ['ALL', 'SELECT', '--SELECT--', '--ALL--', 'SELECT DISTRICT', 'SELECT BLOCK', 'SELECT PANCHAYAT']):
                    options.append((value, text))
            
            logger.info(f"Found {len(options)} valid options for {dropdown_id}")
            if options:
                logger.info(f"First few options: {options[:3]}")  # Show first 3 for debugging
            
            return options
            
        except Exception as e:
            logger.error(f"Failed to get options for dropdown {dropdown_id}: {e}")
            return []
    
    def select_dropdown_option(self, dropdown_id, value):
        """Select an option from dropdown by value with better error handling"""
        try:
            # Wait for the dropdown to be present and interactable
            dropdown_element = self.wait.until(EC.presence_of_element_located((By.ID, dropdown_id)))
            
            # Additional wait to ensure dropdown is fully loaded
            time.sleep(2)
            
            dropdown = Select(dropdown_element)
            
            # Log current options for debugging
            current_options = [opt.get_attribute('value') for opt in dropdown.options]
            logger.info(f"Available options in {dropdown_id}: {current_options[:5]}...")  # Show first 5
            
            # Check if the value exists in options
            if value not in current_options:
                logger.error(f"Value '{value}' not found in dropdown '{dropdown_id}'. Available options: {current_options}")
                return False
            
            dropdown.select_by_value(value)
            logger.info(f"Selected value '{value}' in dropdown '{dropdown_id}'")
            
            # For district and block selections, wait longer for dependent dropdowns to load
            if dropdown_id in ['ddl_dist', 'ddl_blk']:
                logger.info(f"Waiting for dependent dropdowns to load after selecting {dropdown_id}")
                time.sleep(8)  # Longer wait for cascading dropdowns
            else:
                time.sleep(3)
            
            return True
            
        except Exception as e:
            logger.error(f"Failed to select value '{value}' in dropdown '{dropdown_id}': {e}")
            return False
    
    def click_view_detail_button(self):
        """Click the View Detail button with improved targeting"""
        try:
            logger.info("Looking for 'View Detail' button")
            
            # Try multiple strategies to find the button
            button_selectors = [
                "//input[@type='submit' and @name='btproceed' and @value='View Detail']",
                "//input[@value='View Detail']",
                "//input[@name='btproceed']",
                "//input[contains(@value, 'View Detail')]"
            ]
            
            button = None
            for selector in button_selectors:
                try:
                    button = self.wait.until(EC.element_to_be_clickable((By.XPATH, selector)))
                    logger.info(f"Found button with selector: {selector}")
                    break
                except TimeoutException:
                    continue
            
            if not button:
                logger.error("View Detail button not found with any selector")
                return False
            
            # Scroll to button if needed
            self.driver.execute_script("arguments[0].scrollIntoView(true);", button)
            time.sleep(1)
            
            # Click using JavaScript to avoid interception issues
            self.driver.execute_script("arguments[0].click();", button)
            
            # Wait longer for results page to load
            time.sleep(8)
            
            logger.info("View Detail button clicked successfully")
            return True
            
        except Exception as e:
            logger.error(f"Failed to click View Detail button: {e}")
            return False
    
    def handle_popup_windows(self):
        """Handle any popup windows or new tabs that might open"""
        try:
            # Get all window handles
            all_windows = self.driver.window_handles
            
            if len(all_windows) > 1:
                logger.info(f"Found {len(all_windows)} windows. Managing windows...")
                
                # Switch to the original window (usually the first one)
                main_window = all_windows[0]
                self.driver.switch_to.window(main_window)
                
                # Close any additional windows
                for window in all_windows[1:]:
                    try:
                        self.driver.switch_to.window(window)
                        self.driver.close()
                    except:
                        pass
                
                # Switch back to main window
                self.driver.switch_to.window(main_window)
                logger.info("Cleaned up popup windows")
            
            return True
        except Exception as e:
            logger.error(f"Error handling popup windows: {e}")
            return False

    def extract_table_data(self):
        """Extract table data from nested iframe structure"""
        try:
            logger.info("Starting table extraction from nested iframe structure")
            
            # Ensure we're in the main content
            self.driver.switch_to.default_content()
            self.handle_popup_windows()
            time.sleep(5)
            
            # Strategy 1: Navigate through the nested iframe structure
            logger.info("Strategy 1: Navigating nested iframes (iframeCNWCW -> pnlContents -> iframe7)")
            result = self.extract_from_nested_iframes()
            if result[0] or result[1]:
                return result
            
            # Strategy 2: Try direct access methods as fallback
            logger.info("Strategy 2: Trying direct iframe access methods")
            result = self.extract_with_direct_methods()
            if result[0] or result[1]:
                return result
            
            # Strategy 3: Comprehensive debugging
            logger.info("Strategy 3: Full page structure analysis")
            return self.debug_full_page_structure()
            
        except Exception as e:
            logger.error(f"Error in extract_table_data: {e}")
            import traceback
            logger.error(f"Traceback: {traceback.format_exc()}")
            return [], []

    def extract_from_nested_iframes(self):
        """Navigate through nested iframe structure: main -> iframeCNWCW -> pnlContents -> iframe7"""
        try:
            # Step 1: Switch to iframeCNWCW
            logger.info("Step 1: Looking for iframeCNWCW")
            iframe_cnwcw = None
            for attempt in range(10):
                try:
                    iframe_cnwcw = self.driver.find_element(By.ID, "iframeCNWCW")
                    logger.info(f"Found iframeCNWCW on attempt {attempt + 1}")
                    break
                except:
                    time.sleep(2)
            
            if not iframe_cnwcw:
                logger.error("iframeCNWCW not found")
                return [], []
            
            self.driver.switch_to.frame(iframe_cnwcw)
            time.sleep(3)
            logger.info("Switched to iframeCNWCW")
            
            # Step 2: Find pnlContents inside iframeCNWCW
            logger.info("Step 2: Looking for pnlContents inside iframeCNWCW")
            pnl_contents = None
            for attempt in range(10):
                try:
                    pnl_contents = self.driver.find_element(By.ID, "pnlContents")
                    logger.info(f"Found pnlContents on attempt {attempt + 1}")
                    break
                except:
                    time.sleep(2)
            
            if not pnl_contents:
                logger.error("pnlContents not found inside iframeCNWCW")
                self.driver.switch_to.default_content()
                return [], []
            
            # Step 3: Find iframe7 inside pnlContents
            logger.info("Step 3: Looking for iframe7 inside pnlContents")
            iframe7 = None
            for attempt in range(10):
                try:
                    iframe7 = pnl_contents.find_element(By.ID, "iframe7")
                    src = iframe7.get_attribute("src")
                    if src:
                        logger.info(f"Found iframe7 with src: {src[:80]}...")
                        break
                except:
                    time.sleep(2)
            
            if not iframe7:
                logger.error("iframe7 not found inside pnlContents")
                self.driver.switch_to.default_content()
                return [], []
            
            # Step 4: Switch to iframe7 and extract table
            logger.info("Step 4: Switching to iframe7 and looking for tables")
            self.driver.switch_to.frame(iframe7)
            time.sleep(4)
            
            # Look for tables
            tables = self.driver.find_elements(By.TAG_NAME, "table")
            logger.info(f"Found {len(tables)} tables in iframe7")
            
            # Extract from the second table if it exists
            target_table = None
            if len(tables) >= 2:
                target_table = tables[1]  # Second table (index 1)
                logger.info("Using second table as requested")
            elif len(tables) == 1:
                target_table = tables[0]  # Only one table available
                logger.info("Only one table found, using it")
            
            if target_table:
                rows = target_table.find_elements(By.TAG_NAME, "tr")
                logger.info(f"Target table has {len(rows)} rows")
                
                result = self.extract_from_table_element(target_table)
                self.driver.switch_to.default_content()
                return result
            else:
                logger.error("No suitable table found in iframe7")
                self.driver.switch_to.default_content()
                return [], []
                
        except Exception as e:
            logger.error(f"Error in nested iframe extraction: {e}")
            try:
                self.driver.switch_to.default_content()
            except:
                pass
            return [], []

    def extract_with_direct_methods(self):
        """Try various direct methods to find and extract table data"""
        try:
            self.driver.switch_to.default_content()
            
            # Method 1: Try to find iframe7 anywhere on the page
            logger.info("Method 1: Looking for iframe7 anywhere on page")
            all_iframes = self.driver.find_elements(By.TAG_NAME, "iframe")
            logger.info(f"Found {len(all_iframes)} total iframes")
            
            for i, iframe in enumerate(all_iframes):
                iframe_id = iframe.get_attribute("id") or f"no-id-{i}"
                iframe_src = iframe.get_attribute("src") or "no-src"
                logger.info(f"  Iframe {i+1}: id={iframe_id}, src={iframe_src[:60]}...")
                
                if "iframe7" in iframe_id.lower() or "workcat" in iframe_src:
                    try:
                        self.driver.switch_to.frame(iframe)
                        tables = self.driver.find_elements(By.TAG_NAME, "table")
                        if len(tables) >= 2:
                            result = self.extract_from_table_element(tables[1])
                            self.driver.switch_to.default_content()
                            if result[0] or result[1]:
                                return result
                        self.driver.switch_to.default_content()
                    except:
                        try:
                            self.driver.switch_to.default_content()
                        except:
                            pass
            
            return [], []
            
        except Exception as e:
            logger.error(f"Error in direct methods: {e}")
            return [], []

    def debug_full_page_structure(self):
        """Comprehensive debugging of page structure"""
        try:
            logger.info("=== FULL PAGE STRUCTURE ANALYSIS ===")
            self.driver.switch_to.default_content()
            
            # Basic page info
            logger.info(f"Current URL: {self.driver.current_url}")
            logger.info(f"Page title: {self.driver.title}")
            
            # Analyze all iframes
            all_iframes = self.driver.find_elements(By.TAG_NAME, "iframe")
            logger.info(f"Total iframes found: {len(all_iframes)}")
            
            for i, iframe in enumerate(all_iframes):
                iframe_id = iframe.get_attribute("id") or f"unnamed-{i}"
                iframe_src = iframe.get_attribute("src") or "no-src"
                logger.info(f"Iframe {i+1}: id='{iframe_id}', src='{iframe_src[:80]}...'")
                
                # Try to examine iframe content
                if iframe_id == "iframeCNWCW":
                    try:
                        logger.info(f"  -> Examining iframeCNWCW content")
                        self.driver.switch_to.frame(iframe)
                        
                        # Look for pnlContents
                        try:
                            pnl = self.driver.find_element(By.ID, "pnlContents")
                            logger.info("    -> Found pnlContents inside iframeCNWCW")
                            
                            # Look for iframe7 inside pnlContents
                            try:
                                iframe7 = pnl.find_element(By.ID, "iframe7")
                                iframe7_src = iframe7.get_attribute("src") or "no-src"
                                logger.info(f"    -> Found iframe7 inside pnlContents with src: {iframe7_src[:60]}...")
                                
                                # Switch to iframe7 and check tables
                                self.driver.switch_to.frame(iframe7)
                                tables = self.driver.find_elements(By.TAG_NAME, "table")
                                logger.info(f"    -> Found {len(tables)} tables in iframe7")
                                
                                for j, table in enumerate(tables):
                                    rows = table.find_elements(By.TAG_NAME, "tr")
                                    logger.info(f"      -> Table {j+1}: {len(rows)} rows")
                                    
                                    if j == 1 and len(rows) > 1:  # Second table with data
                                        logger.info("      -> Attempting extraction from second table")
                                        result = self.extract_from_table_element(table)
                                        self.driver.switch_to.default_content()
                                        if result[0] or result[1]:
                                            logger.info("      -> Successfully extracted data!")
                                            return result
                                
                            except Exception as e:
                                logger.error(f"    -> Error finding iframe7: {e}")
                                
                        except Exception as e:
                            logger.error(f"    -> Error finding pnlContents: {e}")
                            
                        self.driver.switch_to.default_content()
                        
                    except Exception as e:
                        logger.error(f"  -> Error examining iframeCNWCW: {e}")
                        try:
                            self.driver.switch_to.default_content()
                        except:
                            pass
            
            logger.info("=== END STRUCTURE ANALYSIS ===")
            return [], []
            
        except Exception as e:
            logger.error(f"Error in debug analysis: {e}")
            return [], []

    def extract_from_table_element(self, table):
        """Extract data from a specific table element"""
        try:
            rows = table.find_elements(By.TAG_NAME, "tr")
            table_data = []
            headers = []
            
            logger.info(f"Extracting from table with {len(rows)} rows")
            
            for i, row in enumerate(rows):
                cells = row.find_elements(By.TAG_NAME, "td")
                if not cells:
                    cells = row.find_elements(By.TAG_NAME, "th")
                
                if cells:
                    row_data = [cell.text.strip() for cell in cells]
                    
                    # Skip empty rows
                    if not any(cell.strip() for cell in row_data):
                        continue
                    
                    # Skip rows containing "Sub Total" or "Grand Total"
                    if any("sub total" in cell.lower() or "grand total" in cell.lower() for cell in row_data):
                        logger.info(f"Skipping row with totals: {row_data}")
                        continue
                    
                    # First meaningful row is headers
                    if not headers:
                        headers = row_data
                        logger.info(f"Headers: {headers}")
                    else:
                        table_data.append(row_data)
            
            logger.info(f"Extracted {len(table_data)} data rows")
            return headers, table_data
            
        except Exception as e:
            logger.error(f"Error extracting from table element: {e}")
            return [], []

    def forward_fill_work_category_name(self, data):
        """Forward fill null/empty values in the 'work_category_name' column"""
        try:
            if not data:
                return data
            
            target_column = "work_category_name"
            logger.info(f"Applying forward fill to column: {target_column}")
            
            # Apply forward fill
            last_valid_value = None
            filled_count = 0
            
            for i, row in enumerate(data):
                current_value = row.get(target_column, '')
                
                # Check if current value is null/empty
                if not current_value or current_value.strip() == '' or current_value.lower() in ['null', 'none', 'na', '-']:
                    if last_valid_value:
                        row[target_column] = last_valid_value
                        filled_count += 1
                        logger.debug(f"Row {i+1}: Filled empty '{target_column}' with '{last_valid_value}'")
                else:
                    # Update last valid value
                    last_valid_value = current_value.strip()
                    logger.debug(f"Row {i+1}: Found valid '{target_column}': '{last_valid_value}'")
            
            if filled_count > 0:
                logger.info(f"Forward filled {filled_count} empty values in column '{target_column}'")
            else:
                logger.info(f"No empty values found in column '{target_column}' - no forward fill needed")
            
            return data
            
        except Exception as e:
            logger.error(f"Error in forward fill: {e}")
            return data

    def initialize_scraper_session(self, url):
        """Initialize a fresh scraper session"""
        try:
            # Close existing driver if present
            if self.driver:
                try:
                    self.driver.quit()
                except:
                    pass
            
            self.setup_driver()
            
            if not self.navigate_to_page(url):
                return False
            
            if not self.select_radio_button():
                return False
            
            if not self.switch_to_iframe("iframeCNWCW"):
                return False
            
            if not self.select_dropdown_option("ddl_state", "17"):
                return False
            
            logger.info("Scraper session initialized successfully")
            return True
            
        except Exception as e:
            logger.error(f"Failed to initialize scraper session: {e}")
            return False

    def get_blocks_for_district(self, url, dist_value, dist_name):
        """Get all blocks for a specific district with fresh session"""
        try:
            # Create fresh session for this district
            if not self.initialize_scraper_session(url):
                return []
            
            # Select the district
            if not self.select_dropdown_option("ddl_dist", dist_value):
                logger.error(f"Failed to select district {dist_name}")
                return []
            
            # Get blocks
            blocks = self.get_dropdown_options("ddl_blk")
            logger.info(f"Found {len(blocks)} blocks in district {dist_name}")
            return blocks
            
        except Exception as e:
            logger.error(f"Error getting blocks for district {dist_name}: {e}")
            return []

    def get_panchayats_for_block(self, url, dist_value, dist_name, block_value, block_name):
        """Get all panchayats for a specific district/block with fresh session"""
        try:
            # Create fresh session for this block
            if not self.initialize_scraper_session(url):
                return []
            
            # Select district
            if not self.select_dropdown_option("ddl_dist", dist_value):
                logger.error(f"Failed to select district {dist_name}")
                return []
            
            # Select block
            if not self.select_dropdown_option("ddl_blk", block_value):
                logger.error(f"Failed to select block {block_name}")
                return []
            
            # Get panchayats
            panchayats = self.get_dropdown_options("ddl_pan")
            logger.info(f"Found {len(panchayats)} panchayats in block {block_name}")
            return panchayats
            
        except Exception as e:
            logger.error(f"Error getting panchayats for block {block_name}: {e}")
            return []

    def process_single_combination_fresh(self, url, dist_value, dist_name, block_value, block_name, pan_value, pan_name):
        """Process a single combination with completely fresh session"""
        try:
            # Create completely fresh session for this combination
            if not self.initialize_scraper_session(url):
                logger.error("Failed to initialize fresh session")
                return []
            
            # Select district
            if not self.select_dropdown_option("ddl_dist", dist_value):
                logger.error(f"Failed to select district {dist_name}")
                return []
            
            # Select block
            if not self.select_dropdown_option("ddl_blk", block_value):
                logger.error(f"Failed to select block {block_name}")
                return []
            
            # Select panchayat
            if not self.select_dropdown_option("ddl_pan", pan_value):
                logger.error(f"Failed to select panchayat {pan_name}")
                return []
            
            # Click View Detail button
            if not self.click_view_detail_button():
                logger.error("Failed to click View Detail button")
                return []
            
            # Handle any popup windows
            self.handle_popup_windows()
            
            # Extract table data
            headers, data = self.extract_table_data()
            
            if headers and data:
                # Process each row
                processed_data = []
                for i, row in enumerate(data, 1):
                    row_dict = {
                        'state_name': 'MADHYA PRADESH',
                        'state_code': '17',
                        'district_name': dist_name.upper(),
                        'district_code': dist_value,
                        'block_name': block_name.upper(),
                        'block_code': block_value,
                        'panchayat_name': pan_name.upper(),
                        'panchayat_code': pan_value,
                        'financial_year': self.financial_year
                    }
                    
                    # Map table columns
                    if len(headers) >= 3 and len(row) >= 3:
                        row_dict['sr_no'] = row[0] if len(row) > 0 else ''
                        row_dict['work_category_name'] = row[1] if len(row) > 1 else ''
                        row_dict['work_sub_category_name'] = row[2] if len(row) > 2 else ''
                        row_dict['completed_works'] = row[3] if len(row) > 3 else ''
                        row_dict['ongoing_works'] = row[4] if len(row) > 4 else ''
                        row_dict['approved_works'] = row[5] if len(row) > 5 else ''
                    else:
                        # Fallback for unexpected table structure
                        row_dict['sr_no'] = ''
                        row_dict['work_category_name'] = ''
                        row_dict['work_sub_category_name'] = ''
                        row_dict['completed_works'] = ''
                        row_dict['ongoing_works'] = ''
                        row_dict['approved_works'] = ''
                    
                    processed_data.append(row_dict)
                
                # Apply forward fill
                processed_data = self.forward_fill_work_category_name(processed_data)
                
                logger.info(f"Successfully extracted {len(processed_data)} rows")
                return processed_data
            else:
                logger.warning("No data found")
                return []
                
        except Exception as e:
            logger.error(f"Error processing combination: {e}")
            return []

    def scrape_all_combinations_one_by_one(self, url, batch_upload_size=50):
        """Process one combination at a time without collecting all combinations first"""
        try:
            # First create/verify the database table
            if not self.create_table_if_not_exists():
                logger.error("Failed to create/verify database table")
                return False
            
            batch_data = []
            total_processed = 0
            total_uploaded = 0
            total_combinations = 0
            
            # Get initial page setup
            if not self.initialize_scraper_session(url):
                return False
            
            # Get all districts
            logger.info("Getting all available districts")
            districts = self.get_dropdown_options("ddl_dist")
            if not districts:
                logger.error("No districts found")
                return False
            
            logger.info(f"Found {len(districts)} districts to process")
            
            # Process each district one by one
            for dist_idx, (dist_value, dist_name) in enumerate(districts, 1):
                logger.info(f"\n=== Processing District {dist_idx}/{len(districts)}: {dist_name} ===")
                
                # Get blocks for this district
                blocks = self.get_blocks_for_district(url, dist_value, dist_name)
                if not blocks:
                    continue
                
                # Process each block one by one
                for block_idx, (block_value, block_name) in enumerate(blocks, 1):
                    logger.info(f"\n--- Processing Block {block_idx}/{len(blocks)}: {block_name} ---")
                    
                    # Get panchayats for this block
                    panchayats = self.get_panchayats_for_block(url, dist_value, dist_name, block_value, block_name)
                    if not panchayats:
                        continue
                    
                    # Process each panchayat immediately
                    for pan_idx, (pan_value, pan_name) in enumerate(panchayats, 1):
                        total_combinations += 1
                        logger.info(f"\nProcessing combination {total_combinations}: {dist_name}/{block_name}/{pan_name}")
                        
                        # Process this single combination immediately
                        combination_data = self.process_single_combination_fresh(
                            url, dist_value, dist_name, block_value, block_name, pan_value, pan_name
                        )
                        
                        if combination_data:
                            batch_data.extend(combination_data)
                            total_processed += len(combination_data)
                            logger.info(f"Added {len(combination_data)} rows. Total processed: {total_processed}")
                            
                            # Upload when batch size is reached
                            if len(batch_data) >= batch_upload_size:
                                logger.info(f"Uploading batch of {len(batch_data)} rows to database...")
                                if self.upload_data_to_database(batch_data):
                                    total_uploaded += len(batch_data)
                                    logger.info(f"Successfully uploaded batch. Total uploaded: {total_uploaded}")
                                    batch_data = []  # Clear the batch
                                else:
                                    logger.error("Failed to upload batch to database")
                                    return False
                        else:
                            logger.warning(f"No data extracted for {dist_name}/{block_name}/{pan_name}")
            
            # Upload any remaining data in the final batch
            if batch_data:
                logger.info(f"Uploading final batch of {len(batch_data)} rows to database...")
                if self.upload_data_to_database(batch_data):
                    total_uploaded += len(batch_data)
                    logger.info(f"Successfully uploaded final batch. Total uploaded: {total_uploaded}")
                else:
                    logger.error("Failed to upload final batch to database")
                    return False
            
            logger.info(f"\n=== SCRAPING COMPLETED SUCCESSFULLY ===")
            logger.info(f"Total combinations processed: {total_combinations}")
            logger.info(f"Total rows processed: {total_processed}")
            logger.info(f"Total rows uploaded to database: {total_uploaded}")
            
            return True
            
        except Exception as e:
            logger.error(f"Error in scraping process: {e}")
            import traceback
            logger.error(f"Full traceback: {traceback.format_exc()}")
            return False
        
        finally:
            if self.driver:
                try:
                    self.driver.quit()
                    logger.info("WebDriver closed")
                except:
                    pass

    def scrape_limited_combinations_one_by_one(self, url, max_combinations=3):
        """Test version that processes combinations one by one"""
        try:
            # First create/verify the database table
            if not self.create_table_if_not_exists():
                logger.error("Failed to create/verify database table")
                return False
            
            # Get initial setup
            if not self.initialize_scraper_session(url):
                return False
            
            # Get first district
            districts = self.get_dropdown_options("ddl_dist")
            if not districts:
                return False
            
            first_dist_value, first_dist_name = districts[0]
            logger.info(f"Testing with first district: {first_dist_name}")
            
            # Get blocks for first district
            blocks = self.get_blocks_for_district(url, first_dist_value, first_dist_name)
            if not blocks:
                return False
            
            first_block_value, first_block_name = blocks[0]
            logger.info(f"Testing with first block: {first_block_name}")
            
            # Get panchayats for first block
            panchayats = self.get_panchayats_for_block(url, first_dist_value, first_dist_name, first_block_value, first_block_name)
            if not panchayats:
                return False
            
            logger.info(f"Testing with first {max_combinations} panchayats from {first_dist_name}/{first_block_name}")
            
            # Process limited combinations one by one
            all_data = []
            for i, (pan_value, pan_name) in enumerate(panchayats[:max_combinations], 1):
                logger.info(f"\nProcessing test combination {i}/{max_combinations}")
                
                combination_data = self.process_single_combination_fresh(
                    url, first_dist_value, first_dist_name, first_block_value, first_block_name, pan_value, pan_name
                )
                
                if combination_data:
                    all_data.extend(combination_data)
                    logger.info(f"Total rows collected so far: {len(all_data)}")
            
            # Upload test data
            if all_data:
                logger.info(f"Uploading {len(all_data)} test rows to database...")
                success = self.upload_data_to_database(all_data)
                if success:
                    logger.info(f"Test completed successfully! {len(all_data)} rows uploaded to database.")
                    return True
                else:
                    logger.error("Failed to upload test data to database")
                    return False
            else:
                logger.warning("No test data was collected")
                return False
            
        except Exception as e:
            logger.error(f"Error in limited scraping: {e}")
            return False
        finally:
            if self.driver:
                try:
                    self.driver.quit()
                except:
                    pass

def main():
    """Main function to run the scraper with one-by-one processing"""
    url = "https://nreganarep.nic.in/netnrega/Work_Status_Frame.aspx?page=s&lflag=eng&state_name=MADHYA+PRADESH&state_code=17&fin_year=2025-2026&source=national&Digest=C564str47dxzcQnGC0zgeQ"
    
    try:
        logger.info("Starting NREGA data scraping with one-by-one combination processing...")
        
        # First run a limited test
        logger.info("Running limited test with first 3 combinations...")
        scraper = NREGAScraper(headless=False)
        success = scraper.scrape_limited_combinations_one_by_one(url, max_combinations=3)
        
        if success:
            print(f"Test completed successfully! Data has been uploaded to database table: '{scraper.table_name}'")
            
            # Ask if user wants to proceed with full scraping
            user_input = input("\nTest successful! Do you want to proceed with full scraping? (y/n): ")
            if user_input.lower() == 'y':
                logger.info("Starting full scraping with one-by-one processing...")
                scraper2 = NREGAScraper(headless=False)
                
                # Scrape all combinations one by one
                full_success = scraper2.scrape_all_combinations_one_by_one(url, batch_upload_size=50)
                
                if full_success:
                    print(f"Full scraping completed successfully! All data uploaded to database table: '{scraper2.table_name}'")
                else:
                    logger.error("Full scraping failed")
            else:
                print("Full scraping skipped by user.")
        else:
            logger.error("Test scraping failed")
            
    except Exception as e:
        logger.error(f"Error in main execution: {e}")
        import traceback
        logger.error(f"Full traceback: {traceback.format_exc()}")

if __name__ == "__main__":
    main()