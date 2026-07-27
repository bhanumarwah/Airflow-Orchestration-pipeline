from base_scraper import BaseScraper
import logging
from typing import Dict, Any, List, Optional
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
import re

logger = logging.getLogger(__name__)

class DigestAwareEmploymentScraper(BaseScraper):
    """
    Employment Pattern scraper that handles digest parameter issues
    by using proper navigation and fresh page loads
    """
    
    def __init__(self, report_config: Dict[str, Any]):
        super().__init__(report_config)
        
        self.report_id = report_config['id']
        self.report_name = report_config['Report_name']
        self.report_url = report_config['Report_url']
        self.url = self.report_url
        self.level = report_config.get('Level', 'PANCHAYAT').upper()
        self.table_name = report_config['table_name']
        self.schema = report_config['Schema']
        
        # Parse scraper config
        config_json = report_config.get('scraper_config') or report_config.get('html_parser')
        if isinstance(config_json, str):
            self.scraper_config = json.loads(config_json)
        else:
            self.scraper_config = config_json or {}
            
        self.column_mappings = self.scraper_config.get('column_mappings', {})
        self.table_identifier = self.scraper_config.get('table_identifier', {'id': 't1'})
        self.skip_rows = 3  # Skip 3 header rows based on diagnostic
        
        self.db = Database()
        self.driver = None
        
        # Track successful extractions
        self.successful_extractions = 0
        self.failed_extractions = 0
        
        self.logger.info(f"Initialized Digest-Aware Employment scraper for {self.report_name}")

    def _setup_selenium_driver(self) -> bool:
        """Setup Selenium driver with longer timeouts for digest issues"""
        try:
            options = Options()
            options.add_argument("--log-level=3")
            # Remove headless for debugging digest issues
            # options.add_argument("--headless")
            options.add_argument("--no-sandbox")
            options.add_argument("--disable-dev-shm-usage")
            options.add_argument("--disable-gpu")
            options.add_argument("--window-size=1920,1080")
            
            # Add options to handle network issues
            options.add_argument("--disable-extensions")
            options.add_argument("--disable-plugins")
            options.add_argument("--disable-images")
            
            service = Service(ChromeDriverManager().install())
            self.driver = webdriver.Chrome(service=service, options=options)
            self.driver.set_page_load_timeout(60)  # Increased timeout
            self.driver.implicitly_wait(10)
            
            self.logger.info("Selenium driver setup successfully")
            return True
            
        except Exception as e:
            self.logger.error(f"Failed to setup Selenium driver: {e}")
            return False

    def _cleanup_driver(self):
        """Clean up driver"""
        try:
            if self.driver:
                self.driver.quit()
                self.driver = None
        except Exception as e:
            self.logger.error(f"Error cleaning up driver: {e}")

    def scrape_data(self) -> bool:
        """Main scraping method with digest awareness"""
        try:
            self.logger.info(f"Starting digest-aware scraping for {self.report_name}")
            
            if not self.create_table_from_schema():
                self.logger.error("Failed to create table")
                return False

            if not self._setup_selenium_driver():
                return False

            try:
                # Always start from the main page to get fresh digest
                self.logger.info("Loading main page to get fresh session")
                self.driver.get(self.url)
                
                # Wait for page to fully load
                WebDriverWait(self.driver, 30).until(
                    EC.presence_of_element_located((By.TAG_NAME, "body"))
                )
                
                # Check if page loaded correctly
                if not self._verify_page_loaded():
                    self.logger.error("Main page did not load correctly")
                    return False

                # Process based on level
                if self.level == 'DISTRICT':
                    return self._process_district_level()
                elif self.level == 'BLOCK':
                    return self._process_block_level()
                elif self.level == 'PANCHAYAT':
                    return self._process_panchayat_level()
                else:
                    self.logger.error(f"Unsupported level: {self.level}")
                    return False

            finally:
                self._cleanup_driver()

        except Exception as e:
            self.logger.error(f"Error in digest-aware scraping: {str(e)}")
            self.logger.error(traceback.format_exc())
            self._cleanup_driver()
            return False

    def _verify_page_loaded(self) -> bool:
        """Verify that the page loaded correctly and has expected elements"""
        try:
            # Check for expected title
            title = self.driver.title
            if "Work Demand Pattern" not in title:
                self.logger.error(f"Unexpected page title: {title}")
                return False
            
            # Check for table t1 and t2
            t1_exists = len(self.driver.find_elements(By.ID, "t1")) > 0
            t2_exists = len(self.driver.find_elements(By.ID, "t2")) > 0
            
            if not t1_exists:
                self.logger.error("Table t1 not found on page")
                return False
                
            if not t2_exists:
                self.logger.error("Table t2 not found on page")
                return False
            
            self.logger.info("✅ Page verification passed")
            return True
            
        except Exception as e:
            self.logger.error(f"Error verifying page: {e}")
            return False

    def _process_district_level(self) -> bool:
        """Process district level data"""
        try:
            self.logger.info("Processing DISTRICT level data")
            
            # Handle radio buttons and extract data from current page
            if self._handle_radio_buttons_with_retry():
                data = self._extract_table_data_with_retry()
                if data:
                    self.logger.info(f"Extracted {len(data)} district records")
                    if self.save_data(data):
                        self.successful_extractions += len(data)
                        return True
                    else:
                        self.logger.error("Failed to save district data")
                        return False
                else:
                    self.logger.error("No data extracted for district level")
                    return False
            else:
                self.logger.error("Failed to handle radio buttons for district level")
                return False

        except Exception as e:
            self.logger.error(f"Error processing district level: {e}")
            return False

    def _process_block_level(self) -> bool:
        """Process block level data with fresh navigation"""
        try:
            self.logger.info("Processing BLOCK level data")
            
            # Get district links from the current page
            district_links = self._get_fresh_district_links()
            self.logger.info(f"Found {len(district_links)} districts")
            
            total_blocks = 0
            
            for district_link in district_links:
                try:
                    district_name = district_link['name']
                    self.logger.info(f"Processing district: {district_name}")
                    
                    # Click the district link (don't use href directly)
                    if self._navigate_to_district(district_link):
                        # Extract block data from this district page
                        if self._handle_radio_buttons_with_retry():
                            block_data = self._extract_table_data_with_retry()
                            if block_data:
                                total_blocks += len(block_data)
                                self.logger.info(f"Extracted {len(block_data)} blocks for {district_name}")
                                
                                if self.save_data(block_data):
                                    self.successful_extractions += len(block_data)
                                else:
                                    self.logger.error(f"Failed to save block data for {district_name}")
                                    self.failed_extractions += len(block_data)
                            else:
                                self.logger.warning(f"No block data extracted for {district_name}")
                                self.failed_extractions += 1
                        else:
                            self.logger.error(f"Failed to handle radio buttons for {district_name}")
                            self.failed_extractions += 1
                    else:
                        self.logger.error(f"Failed to navigate to district {district_name}")
                        self.failed_extractions += 1
                    
                    # Add delay between districts
                    time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                    
                    # Return to main page for next district
                    self._return_to_main_page()
                    
                except Exception as e:
                    self.logger.error(f"Error processing district {district_name}: {e}")
                    self.failed_extractions += 1
                    continue

            self.logger.info(f"Block level processing completed. Total blocks: {total_blocks}")
            self.logger.info(f"Successful extractions: {self.successful_extractions}, Failed: {self.failed_extractions}")
            return total_blocks > 0

        except Exception as e:
            self.logger.error(f"Error in block level processing: {e}")
            return False

    def _process_panchayat_level(self) -> bool:
        """Process panchayat level data with fresh navigation"""
        try:
            self.logger.info("Processing PANCHAYAT level data")
            
            district_links = self._get_fresh_district_links()
            self.logger.info(f"Found {len(district_links)} districts")
            
            total_panchayats = 0
            
            for district_link in district_links:
                try:
                    district_name = district_link['name']
                    self.logger.info(f"Processing district: {district_name}")
                    
                    # Navigate to district
                    if self._navigate_to_district(district_link):
                        # Get block links from district page
                        block_links = self._get_fresh_block_links()
                        self.logger.info(f"Found {len(block_links)} blocks in {district_name}")
                        
                        # Process each block
                        for block_link in block_links:
                            try:
                                block_name = block_link['name']
                                self.logger.info(f"Processing block: {block_name}")
                                
                                # Navigate to block
                                if self._navigate_to_block(block_link):
                                    # Extract panchayat data
                                    if self._handle_radio_buttons_with_retry():
                                        panchayat_data = self._extract_table_data_with_retry()
                                        if panchayat_data:
                                            total_panchayats += len(panchayat_data)
                                            self.logger.info(f"Extracted {len(panchayat_data)} panchayats for {block_name}")
                                            
                                            if self.save_data(panchayat_data):
                                                self.successful_extractions += len(panchayat_data)
                                            else:
                                                self.logger.error(f"Failed to save panchayat data for {block_name}")
                                                self.failed_extractions += len(panchayat_data)
                                        else:
                                            self.logger.warning(f"No panchayat data extracted for {block_name}")
                                            self.failed_extractions += 1
                                    else:
                                        self.logger.error(f"Failed to handle radio buttons for {block_name}")
                                        self.failed_extractions += 1
                                else:
                                    self.logger.error(f"Failed to navigate to block {block_name}")
                                    self.failed_extractions += 1
                                
                                # Delay between blocks
                                time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                                
                            except Exception as e:
                                self.logger.error(f"Error processing block {block_name}: {e}")
                                self.failed_extractions += 1
                                continue
                    
                    # Return to main page for next district
                    self._return_to_main_page()
                    time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                    
                except Exception as e:
                    self.logger.error(f"Error processing district {district_name}: {e}")
                    self.failed_extractions += 1
                    continue

            self.logger.info(f"Panchayat level processing completed. Total panchayats: {total_panchayats}")
            self.logger.info(f"Successful extractions: {self.successful_extractions}, Failed: {self.failed_extractions}")
            return total_panchayats > 0

        except Exception as e:
            self.logger.error(f"Error in panchayat level processing: {e}")
            return False

    def _get_fresh_district_links(self) -> List[Dict[str, Any]]:
        """Get fresh district links from current page"""
        try:
            district_links = []
            
            # Find all district links
            links = self.driver.find_elements(By.XPATH, "//a[contains(@href, 'district_code=')]")
            
            for link in links:
                try:
                    href = link.get_attribute('href')
                    name = link.text.strip()
                    
                    if href and name:
                        district_links.append({
                            'name': name,
                            'href': href,
                            'element': link  # Store the actual element for clicking
                        })
                        
                except Exception as e:
                    continue
            
            self.logger.info(f"Found {len(district_links)} fresh district links")
            return district_links
            
        except Exception as e:
            self.logger.error(f"Error getting fresh district links: {e}")
            return []

    def _get_fresh_block_links(self) -> List[Dict[str, Any]]:
        """Get fresh block links from current district page"""
        try:
            block_links = []
            
            # Wait for page to load
            WebDriverWait(self.driver, 30).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            # Find all block links
            links = self.driver.find_elements(By.XPATH, "//a[contains(@href, 'block_code=')]")
            
            for link in links:
                try:
                    href = link.get_attribute('href')
                    name = link.text.strip()
                    
                    if href and name:
                        block_links.append({
                            'name': name,
                            'href': href,
                            'element': link
                        })
                        
                except Exception as e:
                    continue
            
            self.logger.info(f"Found {len(block_links)} fresh block links")
            return block_links
            
        except Exception as e:
            self.logger.error(f"Error getting fresh block links: {e}")
            return []

    def _navigate_to_district(self, district_link: Dict[str, Any]) -> bool:
        """Navigate to district page using element click"""
        try:
            district_name = district_link['name']
            
            # Try clicking the element first (preserves session)
            try:
                element = district_link['element']
                self.driver.execute_script("arguments[0].scrollIntoView(true);", element)
                time.sleep(1)
                element.click()
                
                # Wait for page to load
                WebDriverWait(self.driver, 30).until(
                    EC.presence_of_element_located((By.TAG_NAME, "body"))
                )
                
                # Verify we're on the right page
                if self._verify_page_loaded():
                    self.logger.info(f"✅ Successfully navigated to district {district_name}")
                    return True
                else:
                    self.logger.warning(f"Page verification failed after clicking to {district_name}")
                    
            except Exception as e:
                self.logger.warning(f"Element click failed for {district_name}: {e}")
            
            # Fallback: use direct URL navigation
            try:
                href = district_link['href']
                self.driver.get(href)
                
                WebDriverWait(self.driver, 30).until(
                    EC.presence_of_element_located((By.TAG_NAME, "body"))
                )
                
                if self._verify_page_loaded():
                    self.logger.info(f"✅ Successfully navigated to district {district_name} via URL")
                    return True
                else:
                    self.logger.error(f"Page verification failed for {district_name} via URL")
                    return False
                    
            except Exception as e:
                self.logger.error(f"URL navigation failed for {district_name}: {e}")
                return False
                
        except Exception as e:
            self.logger.error(f"Error navigating to district {district_link['name']}: {e}")
            return False

    def _navigate_to_block(self, block_link: Dict[str, Any]) -> bool:
        """Navigate to block page"""
        try:
            block_name = block_link['name']
            
            # Try element click first
            try:
                element = block_link['element']
                self.driver.execute_script("arguments[0].scrollIntoView(true);", element)
                time.sleep(1)
                element.click()
                
                WebDriverWait(self.driver, 30).until(
                    EC.presence_of_element_located((By.TAG_NAME, "body"))
                )
                
                if self._verify_page_loaded():
                    self.logger.info(f"✅ Successfully navigated to block {block_name}")
                    return True
                    
            except Exception as e:
                self.logger.warning(f"Element click failed for block {block_name}: {e}")
            
            # Fallback: direct URL
            try:
                href = block_link['href']
                self.driver.get(href)
                
                WebDriverWait(self.driver, 30).until(
                    EC.presence_of_element_located((By.TAG_NAME, "body"))
                )
                
                if self._verify_page_loaded():
                    self.logger.info(f"✅ Successfully navigated to block {block_name} via URL")
                    return True
                else:
                    return False
                    
            except Exception as e:
                self.logger.error(f"URL navigation failed for block {block_name}: {e}")
                return False
                
        except Exception as e:
            self.logger.error(f"Error navigating to block {block_link['name']}: {e}")
            return False

    def _return_to_main_page(self):
        """Return to main page to refresh session"""
        try:
            self.logger.info("Returning to main page for fresh session")
            self.driver.get(self.url)
            
            WebDriverWait(self.driver, 30).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            time.sleep(2)  # Give page time to fully load
            
        except Exception as e:
            self.logger.error(f"Error returning to main page: {e}")

    def _handle_radio_buttons_with_retry(self, max_retries: int = 3) -> bool:
        """Handle radio buttons with retry logic"""
        try:
            for attempt in range(max_retries):
                try:
                    self.logger.info(f"Handling radio buttons (attempt {attempt + 1}/{max_retries})")
                    
                    # Find table t2
                    t2_table = self.driver.find_element(By.ID, "t2")
                    radio_buttons = t2_table.find_elements(By.XPATH, ".//input[@type='radio']")
                    
                    if len(radio_buttons) == 0:
                        self.logger.warning("No radio buttons found in table t2")
                        return True  # Continue without radio button interaction
                    
                    # Group radio buttons
                    radio_groups = {}
                    for rb in radio_buttons:
                        name = rb.get_attribute('name')
                        if name:
                            if name not in radio_groups:
                                radio_groups[name] = []
                            radio_groups[name].append(rb)
                    
                    # Select radio buttons: All, Both, All
                    selections = ['All', 'Both', 'All']
                    group_names = list(radio_groups.keys())
                    
                    for group_idx, group_name in enumerate(group_names[:len(selections)]):
                        buttons = radio_groups[group_name]
                        target = selections[group_idx].lower()
                        
                        selected = False
                        for button in buttons:
                            try:
                                value = button.get_attribute('value') or ""
                                
                                # Check if this matches our target
                                if ((target == "all" and (value == "0" or "all" in value.lower())) or
                                    (target == "both" and value.lower() == "both")):
                                    
                                    # Click the button
                                    self.driver.execute_script("arguments[0].click();", button)
                                    time.sleep(2)
                                    selected = True
                                    self.logger.info(f"Selected {target} for group {group_name}")
                                    break
                                    
                            except Exception as e:
                                continue
                        
                        if not selected and buttons:
                            # Fallback: click first button
                            try:
                                self.driver.execute_script("arguments[0].click();", buttons[0])
                                time.sleep(2)
                                self.logger.info(f"Selected first button for group {group_name}")
                            except:
                                pass
                    
                    # Wait for updates
                    time.sleep(5)
                    return True
                    
                except Exception as e:
                    self.logger.warning(f"Radio button attempt {attempt + 1} failed: {e}")
                    if attempt < max_retries - 1:
                        time.sleep(3)
                        continue
                    else:
                        self.logger.error("All radio button attempts failed")
                        return False
            
            return False
            
        except Exception as e:
            self.logger.error(f"Error in radio button handling: {e}")
            return False

    def _extract_table_data_with_retry(self, max_retries: int = 3) -> List[Dict[str, Any]]:
        """Extract table data with retry logic"""
        try:
            for attempt in range(max_retries):
                try:
                    self.logger.info(f"Extracting table data (attempt {attempt + 1}/{max_retries})")
                    
                    # Find table t1
                    t1_table = self.driver.find_element(By.ID, "t1")
                    all_rows = t1_table.find_elements(By.TAG_NAME, "tr")
                    
                    if len(all_rows) <= self.skip_rows:
                        self.logger.warning(f"Table t1 has only {len(all_rows)} rows, not enough data")
                        if attempt < max_retries - 1:
                            time.sleep(3)
                            continue
                        else:
                            return []
                    
                    data_rows = all_rows[self.skip_rows:]
                    self.logger.info(f"Processing {len(data_rows)} data rows from table t1")
                    
                    # Get URL parameters
                    current_url = self.driver.current_url
                    parsed_url = urlparse(current_url)
                    params = parse_qs(parsed_url.query)
                    
                    # Get financial year
                    financial_year = params.get('fin_year', [''])[0]
                    if not financial_year:
                        current_date = datetime.now()
                        if current_date.month <= 3:
                            financial_year = f"{current_date.year-1}-{current_date.year}"
                        else:
                            financial_year = f"{current_date.year}-{current_date.year+1}"
                    
                    data = []
                    valid_rows = 0
                    
                    for row_idx, row in enumerate(data_rows):
                        try:
                            cells = row.find_elements(By.TAG_NAME, "td")
                            
                            if len(cells) < 2:
                                continue
                            
                            cell_values = [cell.text.strip() for cell in cells]
                            
                            # Skip empty rows and total rows
                            if not any(cell_values) or 'total' in cell_values[0].lower():
                                continue
                            
                            # Build row data
                            row_data = {
                                'state_name': params.get('state_name', [''])[0],
                                'state_code': params.get('state_code', [''])[0],
                                'financial_year': financial_year,
                                'created_at': datetime.now()
                            }
                            
                            # Add level-specific fields
                            if self.level != 'DISTRICT':
                                row_data.update({
                                    'district_name': params.get('district_name', [''])[0],
                                    'district_code': params.get('district_code', [''])[0]
                                })
                            
                            if self.level == 'PANCHAYAT':
                                row_data.update({
                                    'block_name': params.get('block_name', [''])[0],
                                    'block_code': params.get('block_code', [''])[0]
                                })
                            
                            # Map columns
                            for col_idx, cell_value in enumerate(cell_values):
                                if col_idx == 1:  # Location name
                                    if self.level == 'DISTRICT':
                                        row_data['district_name'] = cell_value
                                    elif self.level == 'BLOCK':
                                        row_data['block_name'] = cell_value
                                    elif self.level == 'PANCHAYAT':
                                        row_data['panchayat_name'] = cell_value
                                else:
                                    row_data[f'column_{col_idx}'] = cell_value
                            
                            data.append(row_data)
                            valid_rows += 1
                            
                        except Exception as e:
                            self.logger.debug(f"Error processing row {row_idx}: {e}")
                            continue
                    
                    if len(data) > 0:
                        self.logger.info(f"✅ Successfully extracted {len(data)} rows")
                        return data
                    else:
                        self.logger.warning(f"No valid data extracted on attempt {attempt + 1}")
                        if attempt < max_retries - 1:
                            time.sleep(3)
                            continue
                        else:
                            return []
                    
                except Exception as e:
                    self.logger.warning(f"Data extraction attempt {attempt + 1} failed: {e}")
                    if attempt < max_retries - 1:
                        time.sleep(3)
                        continue
                    else:
                        return []
            
            return []
            
        except Exception as e:
            self.logger.error(f"Error in table data extraction: {e}")
            return []

    def save_data(self, data: List[Dict[str, Any]]) -> bool:
        """Save data to database"""
        try:
            if not data:
                return False
            return self.db.insert_data(self.table_name, data)
        except Exception as e:
            self.logger.error(f"Error saving data: {e}")
            return False

    def create_table_from_schema(self) -> bool:
        """Create table from schema"""
        try:
            if not self.schema:
                return False
            self.db.execute_query(self.schema)
            return True
        except Exception as e:
            self.logger.error(f"Error creating table: {e}")
            return False


# Usage function
def create_digest_aware_scraper(report_url: str, level: str = 'PANCHAYAT'):
    """Create digest-aware employment scraper"""
    
    report_config = {
        'id': 'employment_pattern_digest_aware',
        'Report_name': 'Employment Pattern (Digest Aware)',
        'Report_url': report_url,
        'Level': level.upper(),
        'table_name': f'employment_pattern_{level.lower()}_digest_aware',
        'Schema': f'''
            CREATE TABLE IF NOT EXISTS employment_pattern_{level.lower()}_digest_aware (
                id SERIAL PRIMARY KEY,
                state_name VARCHAR(255),
                state_code VARCHAR(10),
                financial_year VARCHAR(20),
                {"district_name VARCHAR(255)," if level.upper() != "STATE" else ""}
                {"district_code VARCHAR(10)," if level.upper() != "STATE" else ""}
                {"block_name VARCHAR(255)," if level.upper() == "PANCHAYAT" else ""}
                {"block_code VARCHAR(10)," if level.upper() == "PANCHAYAT" else ""}
                {"panchayat_name VARCHAR(255)," if level.upper() == "PANCHAYAT" else ""}
                column_0 TEXT,
                column_1 TEXT,
                column_2 TEXT,
                column_3 TEXT,
                column_4 TEXT,
                column_5 TEXT,
                column_6 TEXT,
                column_7 TEXT,
                column_8 TEXT,
                column_9 TEXT,
                column_10 TEXT,
                column_11 TEXT,
                column_12 TEXT,
                column_13 TEXT,
                column_14 TEXT,
                column_15 TEXT,
                column_16 TEXT,
                column_17 TEXT,
                column_18 TEXT,
                column_19 TEXT,
                column_20 TEXT,
                column_21 TEXT,
                column_22 TEXT,
                column_23 TEXT,
                column_24 TEXT,
                column_25 TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(state_code, district_code, {"block_code, " if level.upper() == "PANCHAYAT" else ""}{"panchayat_name, " if level.upper() == "PANCHAYAT" else ""}financial_year)
            );
        ''',
        'scraper_config': {}
    }
    
    return DigestAwareEmploymentScraper(report_config)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
    
    # Test URL
    url = "https://nreganarep.nic.in/netnrega/demand_emp_demand.aspx?lflag=eng&file1=empprov&page1=s&state_name=MADHYA%20PRADESH&state_code=17&fin=2025-2026&fin_year=2025-2026&source=national&Digest=sRYXdxOlsMeT1HzsGYElCg"
    
    scraper = create_digest_aware_scraper(url, 'DISTRICT')
    success = scraper.scrape_data()
    
    print(f"Scraper completed: {'✅ Success' if success else '❌ Failed'}")
    print(f"Successful extractions: {scraper.successful_extractions}")
    print(f"Failed extractions: {scraper.failed_extractions}")