from base_scraper import BaseScraper
import logging
from typing import Dict, Any, List, Optional
import time
import pandas as pd
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.options import Options
from selenium.common.exceptions import TimeoutException, NoSuchElementException
from webdriver_manager.chrome import ChromeDriverManager
from config import SCRAPER_CONFIG
from database import Database
import traceback
from datetime import datetime
from urllib.parse import parse_qs, urlparse
import json

logger = logging.getLogger(__name__)

class EmploymentDemandScraper(BaseScraper):
    """
    Employment Demand Pattern scraper for demand_emp_demand.aspx pages
    Fixed version with proper navigation and column mapping based on debug script
    """
    
    def __init__(self, report_config: Dict[str, Any]):
        # Initialize base class
        super().__init__(report_config)
        
        # Extract config from master table
        self.report_id = report_config['id']
        self.report_name = report_config['Report_name']
        self.report_url = report_config['Report_url']
        self.url = self.report_url
        self.level = report_config.get('Level', 'PANCHAYAT').upper()
        self.table_name = report_config['table_name']
        self.schema = report_config['Schema']
        
        # Parse scraper config JSON - Read from html_parser field specifically
        config_json = report_config.get('html_parser')
        if isinstance(config_json, str):
            try:
                self.scraper_config = json.loads(config_json)
                self.logger.info(f"Successfully loaded scraper config from html_parser field")
                self.logger.debug(f"Raw html_parser content: {config_json}")
            except json.JSONDecodeError as e:
                self.logger.error(f"Failed to parse html_parser JSON: {e}")
                self.logger.error(f"Raw content: {config_json}")
                self.scraper_config = {}
        elif isinstance(config_json, dict):
            self.scraper_config = config_json
            self.logger.info(f"Loaded scraper config as dictionary from html_parser field")
        else:
            self.logger.warning(f"html_parser field is empty or invalid type: {type(config_json)}")
            self.scraper_config = {}
        
        # Extract specific configurations for employment demand scraping
        self.column_mappings = self.scraper_config.get('column_mappings', {})
        self.table_identifier = self.scraper_config.get('table_identifier', {})
        self.skip_rows = self.scraper_config.get('skip_rows', 5)  # Increased from 4 to 5
        self.radio_button_options = self.scraper_config.get('radio_button_options', ['Both'])
        self.target_table_index = self.scraper_config.get('target_table_index', 8)
        
        # Debug log the configurations
        self.logger.info(f"Loaded configurations:")
        self.logger.info(f"  - Column mappings: {self.column_mappings}")
        self.logger.info(f"  - Skip rows: {self.skip_rows}")
        self.logger.info(f"  - Radio button options: {self.radio_button_options}")
        self.logger.info(f"  - Target table index: {self.target_table_index}")
        
        self.db = Database()
        self.driver = None
        
        # Get actual table columns from database
        self.actual_table_columns = self._get_table_columns()
        self.column_types = self._get_column_types()
        
        self.logger.info(f"Initialized Employment Demand scraper for report {self.report_id}")
        self.logger.info(f"Table columns: {self.actual_table_columns}")
        self.logger.info(f"Column mappings: {self.column_mappings}")

    def _get_column_types(self) -> Dict[str, str]:
        """Get column types from the database table"""
        try:
            query = """
                SELECT column_name, data_type 
                FROM information_schema.columns 
                WHERE table_name = %s 
                ORDER BY ordinal_position
            """
            result = self.db.fetch_all(query, (self.table_name,))
            column_types = {row['column_name']: row['data_type'] for row in result}
            self.logger.info(f"Found column types for {len(column_types)} columns")
            return column_types
        except Exception as e:
            self.logger.error(f"Error getting column types: {e}")
            return {}

    def _get_table_columns(self) -> List[str]:
        """Get actual column names from the database table"""
        try:
            query = """
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name = %s 
                ORDER BY ordinal_position
            """
            result = self.db.fetch_all(query, (self.table_name,))
            columns = [row['column_name'] for row in result]
            self.logger.info(f"Found {len(columns)} columns in table {self.table_name}")
            return columns
        except Exception as e:
            self.logger.error(f"Error getting table columns: {e}")
            return []

    def _setup_selenium_driver(self) -> bool:
        """Setup Selenium Chrome driver"""
        try:
            options = Options()
            options.add_argument("--log-level=3")
            options.add_argument("--headless")
            options.add_argument("--no-sandbox")
            options.add_argument("--disable-dev-shm-usage")
            options.add_argument("--disable-gpu")
            options.add_argument("--window-size=1920,1080")
            options.add_argument("--disable-blink-features=AutomationControlled")
            options.add_experimental_option("excludeSwitches", ["enable-automation"])
            options.add_experimental_option('useAutomationExtension', False)
            
            service = Service(ChromeDriverManager().install())
            self.driver = webdriver.Chrome(service=service, options=options)
            self.driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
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

    def debug_configuration(self):
        """Debug method to check configuration loaded from database"""
        self.logger.info("=== CONFIGURATION DEBUG ===")
        self.logger.info(f"Report ID: {self.report_id}")
        self.logger.info(f"Report Name: {self.report_name}")
        self.logger.info(f"Level: {self.level}")
        self.logger.info(f"Raw scraper_config: {self.scraper_config}")
        self.logger.info(f"Column mappings found: {len(self.column_mappings)} mappings")
        
        if self.column_mappings:
            for idx, mapping in self.column_mappings.items():
                self.logger.info(f"  Column {idx}: {mapping}")
        else:
            self.logger.warning("NO COLUMN MAPPINGS FOUND!")
            
        self.logger.info("=== END DEBUG ===")

    def scrape_data(self) -> bool:
        """Main scraping method"""
        total_records = 0
        
        try:
            self.logger.info(f"Starting employment demand scraping for report {self.report_id}")
            
            # Debug configuration first
            self.debug_configuration()
            
            # Create table if it doesn't exist
            if not self.create_table_from_schema():
                self.logger.error("Failed to create table")
                return False

            # Get actual table columns after table creation
            self.actual_table_columns = self._get_table_columns()
            self.column_types = self._get_column_types()

            # Setup Selenium driver
            if not self._setup_selenium_driver():
                return False

            try:
                # Process based on level
                if self.level == 'DISTRICT':
                    self.logger.info("Processing DISTRICT level data")
                    data = self._scrape_employment_data_direct()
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
                
                # Click initial "Both" radio button at state level
                self._click_both_radio_button("state level")
                
                # Get district URLs
                district_urls = self._get_district_urls()
                self.logger.info(f"Found {len(district_urls)} districts")

                # Process based on level
                if self.level == 'BLOCK':
                    self.logger.info("Processing BLOCK level data")
                    total_records = self._process_block_level(district_urls)
                elif self.level == 'PANCHAYAT':
                    self.logger.info("Processing PANCHAYAT level data")
                    total_records = self._process_panchayat_level(district_urls)
                else:
                    self.logger.error(f"Unsupported level: {self.level}")
                    return False

                self.logger.info(f"Employment demand scraping completed. Total records: {total_records}")
                return total_records > 0

            finally:
                self._cleanup_driver()

        except Exception as e:
            self.logger.error(f"Error in employment demand scraping: {str(e)}")
            self.logger.error(traceback.format_exc())
            self._cleanup_driver()
            return False

    def _click_both_radio_button(self, level_description: str):
        """Click 'Both' radio button consistently across all levels"""
        try:
            both_radio = self.driver.find_element(By.XPATH, "//input[@value='Both' and @type='radio']")
            self.driver.execute_script("arguments[0].click();", both_radio)
            self.logger.info(f"✅ Clicked 'Both' radio button at {level_description}")
            time.sleep(3)  # Give time for data to load
        except Exception as e:
            self.logger.warning(f"⚠️ Could not click 'Both' radio button at {level_description}: {e}")

    def _get_district_urls(self) -> List[Dict[str, str]]:
        """Extract district URLs from main page"""
        try:
            district_urls = []
            district_links = self.driver.find_elements(By.XPATH, "//a[contains(@href, 'district_code=')]")
            
            for link in district_links:
                try:
                    href = link.get_attribute('href')
                    name = link.text.strip()
                    
                    if href and name:
                        district_urls.append({
                            'name': name,
                            'url': href
                        })
                except Exception as e:
                    continue
            
            return district_urls
            
        except Exception as e:
            self.logger.error(f"Error extracting district URLs: {str(e)}")
            return []

    def _get_block_urls(self, district_url: str) -> List[Dict[str, str]]:
        """Extract block URLs from district page"""
        try:
            block_urls = []
            
            self.driver.get(district_url)
            WebDriverWait(self.driver, 30).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            # Click "Both" radio button at district level
            self._click_both_radio_button("district level")
            
            block_links = self.driver.find_elements(By.XPATH, "//a[contains(@href, 'block_code=')]")
            
            for link in block_links:
                try:
                    href = link.get_attribute('href')
                    name = link.text.strip()
                    
                    if href and name:
                        block_urls.append({
                            'name': name,
                            'url': href
                        })
                except Exception as e:
                    continue
            
            return block_urls
            
        except Exception as e:
            self.logger.error(f"Error extracting block URLs from {district_url}: {str(e)}")
            return []

    def _process_block_level(self, district_urls: List[Dict[str, str]]) -> int:
        """Process block level data"""
        try:
            total_blocks = 0
            
            for district in district_urls:
                try:
                    district_url = district['url']
                    district_name = district['name']
                    self.logger.info(f"Processing district: {district_name}")

                    self.driver.get(district_url)
                    WebDriverWait(self.driver, 30).until(
                        EC.presence_of_element_located((By.TAG_NAME, "body"))
                    )

                    # Click "Both" radio button at district level
                    self._click_both_radio_button("district level")

                    block_data = self._scrape_employment_data_from_current_page(district_url)
                    if block_data:
                        total_blocks += len(block_data)
                        self.logger.info(f"Saving {len(block_data)} blocks for district {district_name}")
                        if not self.save_data(block_data):
                            self.logger.error(f"Failed to save data for district {district_name}")
                            continue

                    time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])

                except Exception as e:
                    self.logger.error(f"Error processing district {district_name}: {str(e)}")
                    continue

            return total_blocks

        except Exception as e:
            self.logger.error(f"Error in _process_block_level: {str(e)}")
            return 0

    def _process_panchayat_level(self, district_urls: List[Dict[str, str]]) -> int:
        """Process panchayat level data - Fixed navigation based on debug script"""
        try:
            total_panchayats = 0
            
            for district in district_urls:
                try:
                    district_url = district['url']
                    district_name = district['name']
                    self.logger.info(f"Processing district: {district_name}")

                    block_urls = self._get_block_urls(district_url)
                    self.logger.info(f"Found {len(block_urls)} blocks for district {district_name}")

                    for block in block_urls:
                        try:
                            block_url = block['url']
                            block_name = block['name']
                            self.logger.info(f"Processing block: {block_name}")
                            
                            self.driver.get(block_url)
                            WebDriverWait(self.driver, 30).until(
                                EC.presence_of_element_located((By.TAG_NAME, "body"))
                            )
                            
                            # Click "Both" radio button at block level - THIS IS CRITICAL
                            self._click_both_radio_button("block level")
                            
                            # Give extra time for panchayat data to load after clicking Both
                            time.sleep(5)
                            
                            panchayat_data = self._scrape_employment_data_from_current_page(block_url)
                            if panchayat_data:
                                total_panchayats += len(panchayat_data)
                                if not self.save_data(panchayat_data):
                                    self.logger.error(f"Failed to save data for block {block_name}")
                                    continue
                                
                                self.logger.info(f"Processed {len(panchayat_data)} panchayats for block {block_name}")
                            
                            time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                            
                        except Exception as e:
                            self.logger.error(f"Error processing block {block_name}: {e}")
                            continue

                    time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])

                except Exception as e:
                    self.logger.error(f"Error processing district {district_name}: {e}")
                    continue

            return total_panchayats

        except Exception as e:
            self.logger.error(f"Error in _process_panchayat_level: {e}")
            return 0

    def _scrape_employment_data_direct(self) -> List[Dict[str, Any]]:
        """Scrape data directly for district level"""
        try:
            self.logger.info(f"Loading page: {self.url}")
            self.driver.get(self.url)
            
            WebDriverWait(self.driver, 30).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            # Click "Both" radio button for district level
            self._click_both_radio_button("district level direct")
            
            return self._scrape_employment_data_from_current_page(self.url)

        except Exception as e:
            self.logger.error(f"Error scraping employment data: {str(e)}")
            return []

    def _scrape_employment_data_from_current_page(self, current_url: str) -> List[Dict[str, Any]]:
        """Extract data from current page - Fixed table detection and extraction"""
        try:
            # Wait for data to load
            wait = WebDriverWait(self.driver, 30)
            
            # Get all tables
            tables = self.driver.find_elements(By.TAG_NAME, "table")
            self.logger.info(f"Found {len(tables)} tables.")

            # Find the table containing actual data
            target_table = self._find_data_table(tables)
            if not target_table:
                self.logger.error("Could not find a suitable data table")
                return []

            # Extract data from the target table
            return self._extract_table_data_selenium(target_table, current_url)

        except Exception as e:
            self.logger.error(f"Error scraping data from current page: {str(e)}")
            return []

    def _find_data_table(self, tables):
        """Find the table that contains the actual data - improved detection"""
        try:
            for i, table in enumerate(tables):
                try:
                    rows = table.find_elements(By.TAG_NAME, "tr")
                    if len(rows) < 5:  # Need at least some rows
                        continue
                    
                    # Check if this table has data rows with sufficient columns
                    data_rows = rows[self.skip_rows:] if len(rows) > self.skip_rows else rows[1:]
                    
                    for row in data_rows[:3]:  # Check first few data rows
                        cols = row.find_elements(By.TAG_NAME, "td")
                        if len(cols) >= 10:  # Should have at least 10 columns for proper data
                            row_text = [col.text.strip() for col in cols]
                            
                            # Check if this looks like location data
                            if len(row_text) > 1 and row_text[1] and not row_text[1].lower() in ['total', 'grand']:
                                # Check if we have numeric data in subsequent columns
                                numeric_count = 0
                                for cell in row_text[2:8]:  # Check next 6 columns
                                    if cell.isdigit():
                                        numeric_count += 1
                                
                                if numeric_count >= 3:  # At least 3 numeric columns
                                    self.logger.info(f"✅ Found suitable data table at index {i}")
                                    self.logger.info(f"   Sample row: {row_text[:8]}")
                                    return table
                    
                except Exception as e:
                    self.logger.debug(f"Error checking table {i}: {e}")
                    continue
            
            # Fallback to configured table index if no suitable table found
            if self.target_table_index < len(tables):
                self.logger.warning(f"Using fallback table index {self.target_table_index}")
                return tables[self.target_table_index]
            
            self.logger.error("No suitable data table found")
            return None
            
        except Exception as e:
            self.logger.error(f"Error finding data table: {e}")
            return None

    def _extract_table_data_selenium(self, table, url: str) -> List[Dict[str, Any]]:
        """Extract data from table using Selenium - Fixed column mapping"""
        try:
            # Extract all rows
            all_rows = table.find_elements(By.TAG_NAME, "tr")
            
            self.logger.info(f"Table has {len(all_rows)} total rows")
            
            # Log first few rows to understand structure
            for i, row in enumerate(all_rows[:min(6, len(all_rows))]):
                cols = row.find_elements(By.TAG_NAME, "td")
                if not cols:
                    cols = row.find_elements(By.TAG_NAME, "th")
                row_text = [col.text.strip() for col in cols]
                self.logger.info(f"Row {i} ({len(row_text)} columns): {row_text[:10]}")  # Show first 10 columns
            
            # Skip header rows and get data rows
            data_rows = all_rows[self.skip_rows:]
            self.logger.info(f"Processing {len(data_rows)} data rows (skipped first {self.skip_rows} rows)")
            
            # Extract URL parameters for context
            parsed_url = urlparse(url)
            params = parse_qs(parsed_url.query)
            
            # Get financial year
            financial_year = params.get('fin_year', [''])[0] or params.get('fin', [''])[0]
            if not financial_year:
                current_date = datetime.now()
                if current_date.month <= 3:
                    financial_year = f"{current_date.year-1}-{current_date.year}"
                else:
                    financial_year = f"{current_date.year}-{current_date.year+1}"
            
            # Convert to list of dictionaries
            result_data = []
            
            for row_idx, row in enumerate(data_rows):
                try:
                    cols = row.find_elements(By.TAG_NAME, "td")
                    if not cols:
                        continue
                    
                    # Get cell values
                    cell_values = [col.text.strip() for col in cols]
                    
                    # Skip empty rows or rows with all empty values
                    if not any(cell.strip() for cell in cell_values):
                        continue
                        
                    # Skip rows that look like totals
                    if len(cell_values) > 1:
                        location_name = cell_values[1].lower() if len(cell_values) > 1 else ""
                        if any(term in location_name for term in ['total', 'grand', 'sum', 'overall']):
                            self.logger.debug(f"Skipping total row: {cell_values[:5]}")
                            continue
                    
                    self.logger.info(f"Processing data row {row_idx}: {cell_values[1] if len(cell_values) > 1 else 'N/A'} ({len(cell_values)} columns)")
                    
                    # Initialize row data with context data based on level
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
                    if self.column_mappings:
                        mapped_count = 0
                        
                        # Ensure we have enough columns for mapping
                        max_col_idx = max(int(k) for k in self.column_mappings.keys()) if self.column_mappings else 0
                        while len(cell_values) <= max_col_idx:
                            cell_values.append('')
                        
                        # Map each cell value to its corresponding column
                        for col_idx_str, col_config in self.column_mappings.items():
                            col_idx = int(col_idx_str)
                            col_name = col_config.get('name')
                            col_type = col_config.get('type', 'string')
                            
                            if col_name and col_idx < len(cell_values):
                                cell_value = cell_values[col_idx]
                                
                                # Convert value based on type
                                if col_type == 'integer':
                                    value = self.convert_to_int(cell_value) if cell_value else 0
                                elif col_type == 'float':
                                    value = self.convert_to_float(cell_value) if cell_value else 0.0
                                else:
                                    value = str(cell_value).strip() if cell_value else ''
                                
                                # Special handling for location name column (usually index 1)
                                if col_idx == 1:
                                    if self.level == 'DISTRICT':
                                        row_data['district_name'] = value
                                    elif self.level == 'BLOCK':
                                        row_data['block_name'] = value
                                    elif self.level == 'PANCHAYAT':
                                        row_data['panchayat_name'] = value
                                    
                                    # Also map to the configured column name if different
                                    if col_name not in ['district_name', 'block_name', 'panchayat_name']:
                                        row_data[col_name] = value
                                else:
                                    # For all other columns, use the mapping as defined
                                    row_data[col_name] = value
                                
                                if cell_value:  # Only log non-empty mappings
                                    mapped_count += 1
                                    if col_idx <= 5 or 'households' in col_name or 'persons' in col_name:
                                        self.logger.info(f"  ✓ Col {col_idx} ({cell_value}) -> {col_name}")
                        
                        self.logger.info(f"✅ Mapped {mapped_count} columns for {row_data.get('panchayat_name', row_data.get('block_name', row_data.get('district_name', 'Unknown')))}")
                    else:
                        self.logger.error("❌ No column mappings defined!")
                        continue
                    
                    # Only add row if it has meaningful location data
                    location_key = 'panchayat_name' if self.level == 'PANCHAYAT' else 'block_name' if self.level == 'BLOCK' else 'district_name'
                    if row_data.get(location_key):
                        result_data.append(row_data)
                    else:
                        self.logger.warning(f"Skipping row - no {location_key} found")
                    
                except Exception as e:
                    self.logger.error(f"Error processing row {row_idx}: {e}")
                    continue
            
            self.logger.info(f"Successfully extracted {len(result_data)} rows from table")
            if result_data:
                sample_row = result_data[0]
                location_key = 'panchayat_name' if self.level == 'PANCHAYAT' else 'block_name' if self.level == 'BLOCK' else 'district_name'
                self.logger.info(f"Sample location: {sample_row.get(location_key, 'N/A')}")
                
                # Show data columns that were mapped
                data_cols = [k for k in sample_row.keys() if k not in ['state_name', 'state_code', 'district_name', 'district_code', 'block_name', 'block_code', 'financial_year', 'created_at', 'sr_no']]
                self.logger.info(f"Data columns mapped: {len(data_cols)} - {data_cols[:5]}")
            
            return result_data

        except Exception as e:
            self.logger.error(f"Error extracting table data: {str(e)}")
            self.logger.error(traceback.format_exc())
            return []

    def save_data(self, data: List[Dict[str, Any]]) -> bool:
        """Save data to database"""
        try:
            if not data:
                self.logger.warning("No data to save")
                return False

            # Filter data to only include columns that exist in the table
            filtered_data = []
            for row in data:
                filtered_row = {}
                for key, value in row.items():
                    if key in self.actual_table_columns:
                        filtered_row[key] = value
                
                if filtered_row:
                    filtered_data.append(filtered_row)

            if not filtered_data:
                self.logger.warning("No valid data to save after filtering")
                return False

            self.logger.info(f"Saving {len(filtered_data)} rows")
            if filtered_data:
                sample_row = filtered_data[0]
                location_key = 'panchayat_name' if self.level == 'PANCHAYAT' else 'block_name' if self.level == 'BLOCK' else 'district_name'
                self.logger.info(f"Sample row location: {sample_row.get(location_key, 'N/A')}")

            return self.db.insert_data(self.table_name, filtered_data)

        except Exception as e:
            self.logger.error(f"Error saving data: {str(e)}")
            return False

    def create_table_from_schema(self) -> bool:
        """Create table from schema"""
        try:
            if not self.schema:
                self.logger.error("No schema defined")
                return False

            self.db.execute_query(self.schema)
            self.logger.info(f"Created/verified table {self.table_name}")
            return True

        except Exception as e:
            self.logger.error(f"Error creating table: {str(e)}")
            return False


# Factory function to create the scraper
def create_employment_demand_scraper(report_config: Dict[str, Any]) -> EmploymentDemandScraper:
    """Create an Employment Demand scraper with proper configuration"""
    
    # Ensure proper configuration defaults
    if 'scraper_config' not in report_config:
        report_config['scraper_config'] = {}
    
    scraper_config = report_config['scraper_config']
    
    # Set defaults based on debug script findings
    if 'target_table_index' not in scraper_config:
        scraper_config['target_table_index'] = 8
    
    if 'skip_rows' not in scraper_config:
        scraper_config['skip_rows'] = 5  # Increased from 4 to 5
    
    if 'radio_button_options' not in scraper_config:
        scraper_config['radio_button_options'] = ['Both']
    
    return EmploymentDemandScraper(report_config)