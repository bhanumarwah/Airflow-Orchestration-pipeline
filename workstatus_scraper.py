from base_scraper import BaseScraper
import logging
from typing import Dict, Any, List, Optional
from bs4 import BeautifulSoup
import re
from config import SCRAPER_LEVELS, SCRAPER_CONFIG, SCRAPER_STATUS
import traceback
import time
from urllib.parse import parse_qs, urlparse, urlencode, urljoin
from datetime import datetime
import requests
from database import Database
import json
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.options import Options
from selenium.common.exceptions import TimeoutException, NoSuchElementException

logger = logging.getLogger(__name__)

class WorkStatusScraper(BaseScraper):
    def __init__(self, report_config: Dict[str, Any]):
        # Initialize base class first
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
        self.skip_rows = self.scraper_config.get('skip_rows', 5)  # Skip first 5 rows for work status
        self.columns_to_extract = self.scraper_config.get('columns_to_extract', 
            list(range(0, 5)) + list(range(14, 23)) + list(range(26, 38)) + 
            list(range(41, 44)) + list(range(47, 56))
        )
        
        self.db = Database()
        self.driver = None
        
        # Setup Chrome options for Selenium
        self.chrome_options = Options()
        self.chrome_options.add_argument('--headless')
        self.chrome_options.add_argument('--no-sandbox')
        self.chrome_options.add_argument('--disable-dev-shm-usage')
        self.chrome_options.add_argument('--disable-gpu')
        self.chrome_options.add_argument('--window-size=1920,1080')
        
        self.logger.info(f"Initialized WorkStatusScraper for report {self.report_id}: {self.report_name}")

    def start_driver(self):
        """Start the Chrome WebDriver"""
        try:
            self.driver = webdriver.Chrome(options=self.chrome_options)
            self.logger.info("WebDriver started successfully")
        except Exception as e:
            self.logger.error(f"Failed to start WebDriver: {e}")
            raise

    def close_driver(self):
        """Close the WebDriver"""
        if self.driver:
            self.driver.quit()
            self.logger.info("WebDriver closed")

    def scrape_data(self) -> bool:
        """Main scraping method for Work Status report"""
        try:
            self.logger.info(f"Starting scrape_data for WorkStatus report {self.report_id}")
            
            # Create table if it doesn't exist
            if not self.create_table_from_schema():
                self.logger.error("Failed to create table")
                return False

            # Start WebDriver
            self.start_driver()

            try:
                # For district level, scrape directly
                if self.level == 'DISTRICT':
                    self.logger.info("Processing DISTRICT level data")
                    data = self._scrape_district_level(self.url)
                    if data:
                        return self.save_data(data)
                    return False

                # Get initial page to extract district URLs
                self.logger.info(f"Fetching initial page from {self.url}")
                district_urls = self._get_district_urls_selenium(self.url)
                self.logger.info(f"Found {len(district_urls)} districts")

                # Process based on level
                if self.level == 'BLOCK':
                    self.logger.info("Processing BLOCK level data")
                    success = self._process_block_level(district_urls)
                elif self.level == 'PANCHAYAT':
                    self.logger.info("Processing PANCHAYAT level data")
                    success = self._process_panchayat_level(district_urls)
                else:
                    self.logger.error(f"Unsupported level: {self.level}")
                    return False

                self.logger.info(f"Scraping completed with success={success}")
                return success

            finally:
                self.close_driver()

        except Exception as e:
            self.logger.error(f"Error in scrape_data: {str(e)}")
            self.logger.error(traceback.format_exc())
            return False

    def _get_district_urls_selenium(self, url: str) -> List[Dict[str, str]]:
        """Extract district URLs using Selenium"""
        try:
            self.logger.info(f"Navigating to: {url}")
            self.driver.get(url)
            
            # Wait for page to load
            WebDriverWait(self.driver, 30).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            # Click Work Category Wise radio button if present
            try:
                wcw_radio = WebDriverWait(self.driver, 10).until(
                    EC.element_to_be_clickable((By.XPATH, "//input[@type='radio' and @value='WCW']"))
                )
                wcw_radio.click()
                self.logger.info("Clicked Work Category Wise radio button")
                time.sleep(2)
            except TimeoutException:
                self.logger.warning("Work Category Wise radio button not found, continuing...")
            
            # Switch to iframe if present
            try:
                iframe = WebDriverWait(self.driver, 10).until(
                    EC.presence_of_element_located((By.ID, "iframWCW"))
                )
                self.logger.info("Found iframe, switching to it")
                self.driver.switch_to.frame(iframe)
            except TimeoutException:
                self.logger.warning("Iframe not found, working with main document")
            
            # Find district links
            district_urls = []
            try:
                # Look for links with district_code parameter
                links = self.driver.find_elements(By.XPATH, "//a[contains(@href, 'district_code=')]")
                
                for link in links:
                    href = link.get_attribute('href')
                    name = link.text.strip()
                    
                    if href and name:
                        district_urls.append({
                            'name': name,
                            'url': href
                        })
                        self.logger.debug(f"Added district: {name} - {href}")
                
            except Exception as e:
                self.logger.error(f"Error extracting district links: {e}")
            
            # Switch back to default content
            self.driver.switch_to.default_content()
            
            return district_urls
            
        except Exception as e:
            self.logger.error(f"Error getting district URLs: {e}")
            return []

    def _scrape_district_level(self, url: str) -> List[Dict[str, Any]]:
        """Scrape district level data"""
        try:
            self.logger.info(f"Scraping district level data from: {url}")
            table_data = self._scrape_work_status_table(url)
            
            if table_data:
                # Add location info from URL
                parsed_url = urlparse(url)
                params = parse_qs(parsed_url.query)
                
                for row in table_data:
                    row.update({
                        'state_name': params.get('state_name', [''])[0],
                        'state_code': params.get('state_code', [''])[0],
                        'district_name': params.get('district_name', [''])[0],
                        'financial_year': params.get('fin_year', [''])[0]
                    })
            
            return table_data
            
        except Exception as e:
            self.logger.error(f"Error scraping district level: {e}")
            return []

    def _process_block_level(self, district_urls: List[Dict[str, str]]) -> bool:
        """Process data for block level"""
        try:
            total_blocks = 0
            
            for district in district_urls:
                try:
                    district_url = district['url']
                    district_name = district['name']
                    self.logger.info(f"Processing district: {district_name}")
                    
                    # Scrape block data from district page
                    block_data = self._scrape_work_status_table(district_url)
                    
                    if block_data:
                        # Add district info to each row
                        parsed_url = urlparse(district_url)
                        params = parse_qs(parsed_url.query)
                        
                        for row in block_data:
                            row.update({
                                'state_name': params.get('state_name', [''])[0],
                                'state_code': params.get('state_code', [''])[0],
                                'district_name': params.get('district_name', [''])[0],
                                'district_code': params.get('district_code', [''])[0],
                                'financial_year': params.get('fin_year', [''])[0]
                            })
                        
                        total_blocks += len(block_data)
                        self.logger.info(f"Saving {len(block_data)} blocks for district {district_name}")
                        
                        if not self.save_data(block_data):
                            self.logger.error(f"Failed to save data for district {district_name}")
                            continue
                    
                    # Add delay between districts
                    if district != district_urls[-1]:
                        time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                        
                except Exception as e:
                    self.logger.error(f"Error processing district {district_name}: {str(e)}")
                    continue
            
            return total_blocks > 0
            
        except Exception as e:
            self.logger.error(f"Error in _process_block_level: {str(e)}")
            return False

    def _process_panchayat_level(self, district_urls: List[Dict[str, str]]) -> bool:
        """Process data for panchayat level"""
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
                    
                    # Process each block
                    for block in block_urls:
                        try:
                            block_url = block['url']
                            block_name = block['name']
                            
                            # Scrape panchayat data from block page
                            panchayat_data = self._scrape_work_status_table(block_url)
                            
                            if panchayat_data:
                                # Add location info to each row
                                parsed_url = urlparse(block_url)
                                params = parse_qs(parsed_url.query)
                                
                                for row in panchayat_data:
                                    row.update({
                                        'state_name': params.get('state_name', [''])[0],
                                        'state_code': params.get('state_code', [''])[0],
                                        'district_name': params.get('district_name', [''])[0],
                                        'district_code': params.get('district_code', [''])[0],
                                        'block_name': params.get('block_name', [''])[0],
                                        'block_code': params.get('block_code', [''])[0],
                                        'financial_year': params.get('fin_year', [''])[0]
                                    })
                                
                                total_panchayats += len(panchayat_data)
                                
                                if not self.save_data(panchayat_data):
                                    self.logger.error(f"Failed to save data for block {block_name}")
                                    continue
                                
                                self.logger.info(f"Processed {len(panchayat_data)} panchayats for block {block_name}")
                            
                        except Exception as e:
                            self.logger.error(f"Error processing block {block['name']}: {e}")
                            continue
                        
                        # Add delay between blocks
                        if block != block_urls[-1]:
                            time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                    
                except Exception as e:
                    self.logger.error(f"Error processing district {district_name}: {e}")
                    continue
                
                # Add delay between districts
                if district != district_urls[-1]:
                    time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
            
            return total_panchayats > 0
            
        except Exception as e:
            self.logger.error(f"Error in _process_panchayat_level: {e}")
            return False

    def _get_block_urls_selenium(self, district_url: str) -> List[Dict[str, str]]:
        """Extract block URLs from district page using Selenium"""
        try:
            self.logger.info(f"Getting block URLs from: {district_url}")
            self.driver.get(district_url)
            
            # Wait for page to load
            WebDriverWait(self.driver, 30).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            # Click Work Category Wise radio button if present
            try:
                wcw_radio = WebDriverWait(self.driver, 10).until(
                    EC.element_to_be_clickable((By.XPATH, "//input[@type='radio' and @value='WCW']"))
                )
                wcw_radio.click()
                time.sleep(2)
            except TimeoutException:
                pass
            
            # Switch to iframe if present
            try:
                iframe = WebDriverWait(self.driver, 10).until(
                    EC.presence_of_element_located((By.ID, "iframWCW"))
                )
                self.driver.switch_to.frame(iframe)
            except TimeoutException:
                pass
            
            # Find block links
            block_urls = []
            try:
                links = self.driver.find_elements(By.XPATH, "//a[contains(@href, 'block_code=')]")
                
                for link in links:
                    href = link.get_attribute('href')
                    name = link.text.strip()
                    
                    if href and name:
                        block_urls.append({
                            'name': name,
                            'url': href
                        })
                        self.logger.debug(f"Added block: {name} - {href}")
                
            except Exception as e:
                self.logger.error(f"Error extracting block links: {e}")
            
            # Switch back to default content
            self.driver.switch_to.default_content()
            
            return block_urls
            
        except Exception as e:
            self.logger.error(f"Error getting block URLs: {e}")
            return []

    def _scrape_work_status_table(self, url: str, timeout: int = 30) -> List[Dict[str, Any]]:
        """Scrape the work status table from a given URL"""
        try:
            self.logger.info(f"Scraping work status table from: {url}")
            self.driver.get(url)
            
            # Wait for page to load
            WebDriverWait(self.driver, timeout).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            # Click Work Category Wise radio button if present
            try:
                wcw_radio = WebDriverWait(self.driver, 10).until(
                    EC.element_to_be_clickable((By.XPATH, "//input[@type='radio' and @value='WCW']"))
                )
                wcw_radio.click()
                time.sleep(2)
            except TimeoutException:
                pass
            
            # Switch to iframe if present
            try:
                iframe = WebDriverWait(self.driver, 10).until(
                    EC.presence_of_element_located((By.ID, "iframWCW"))
                )
                self.driver.switch_to.frame(iframe)
            except TimeoutException:
                pass
            
            # Find the target div and table
            try:
                div_file = WebDriverWait(self.driver, timeout).until(
                    EC.presence_of_element_located((By.ID, "ContentPlaceHolder1_divFile"))
                )
            except TimeoutException:
                self.logger.error("ContentPlaceHolder1_divFile not found")
                return []
            
            # Find tables within the div
            tables = div_file.find_elements(By.TAG_NAME, "table")
            self.logger.info(f"Found {len(tables)} tables in ContentPlaceHolder1_divFile")
            
            if len(tables) < 3:
                self.logger.error("Less than 3 tables found, cannot extract third table")
                return []
            
            # Extract the third table (index 2)
            target_table = tables[2]
            
            # Get table HTML and parse
            table_html = target_table.get_attribute('outerHTML')
            soup = BeautifulSoup(table_html, 'html.parser')
            table = soup.find('table')
            
            # Switch back to default content
            self.driver.switch_to.default_content()
            
            return self._parse_work_status_table(table)
            
        except Exception as e:
            self.logger.error(f"Error scraping work status table: {e}")
            return []

    def _parse_work_status_table(self, table) -> List[Dict[str, Any]]:
        """Parse the work status table to extract data"""
        try:
            if not table:
                return []
            
            rows = table.find_all('tr')
            if len(rows) <= self.skip_rows:
                self.logger.error(f"Not enough rows in table. Found {len(rows)}, need more than {self.skip_rows}")
                return []
            
            # Skip the specified number of rows
            data_rows = rows[self.skip_rows:]
            self.logger.info(f"Processing {len(data_rows)} data rows after skipping {self.skip_rows} rows")
            
            # Extract data using column_mappings directly (ignore columns_to_extract)
            extracted_data = []
            
            for row_idx, row in enumerate(data_rows):
                try:
                    cells = row.find_all(['td', 'th'])
                    
                    if not cells:
                        continue
                    
                    # Check if this is a total row and skip it
                    is_total_row = False
                    for cell in cells[:3]:  # Check first 3 cells
                        cell_text = cell.get_text(strip=True).lower()
                        if 'total' in cell_text:
                            is_total_row = True
                            break
                    
                    if is_total_row:
                        self.logger.info(f"Skipping total row at index {row_idx}")
                        continue
                    
                    # Extract data based on column_mappings
                    row_data = {}
                    
                    for col_idx_str, col_config in self.column_mappings.items():
                        col_idx = int(col_idx_str)
                        
                        if col_idx < len(cells):
                            cell = cells[col_idx]
                            
                            # Handle links
                            link = cell.find('a')
                            if link:
                                cell_text = link.get_text(strip=True)
                            else:
                                cell_text = cell.get_text(strip=True)
                            
                            # Clean text
                            cell_text = ' '.join(cell_text.split())
                            
                            # Get column name and type
                            col_name = col_config.get('name')
                            col_type = col_config.get('type', 'string')
                            
                            # Convert data types
                            if col_type == 'integer':
                                value = self.convert_to_int(cell_text)
                            elif col_type == 'float':
                                value = self.convert_to_float(cell_text)
                            else:
                                value = cell_text
                            
                            row_data[col_name] = value
                        else:
                            # If column doesn't exist, set default value
                            col_name = col_config.get('name')
                            col_type = col_config.get('type', 'string')
                            
                            if col_type in ['integer', 'float']:
                                row_data[col_name] = 0
                            else:
                                row_data[col_name] = ''
                    
                    if row_data:
                        row_data['created_at'] = datetime.now()
                        extracted_data.append(row_data)
                
                except Exception as e:
                    self.logger.error(f"Error processing row {row_idx}: {e}")
                    continue
            
            self.logger.info(f"Successfully extracted {len(extracted_data)} rows")
            return extracted_data
            
        except Exception as e:
            self.logger.error(f"Error parsing work status table: {e}")
            return []

    def save_data(self, data: List[Dict[str, Any]]) -> bool:
        """Save scraped data to database"""
        try:
            if not data:
                self.logger.warning("No data to save")
                return False
            
            # Use the database insert method
            success = self.db.insert_data(self.table_name, data)
            
            if success:
                self.logger.info(f"Successfully saved {len(data)} records to {self.table_name}")
            else:
                self.logger.error(f"Failed to save data to {self.table_name}")
            
            return success
            
        except Exception as e:
            self.logger.error(f"Error saving data: {str(e)}")
            return False

    def create_table_from_schema(self) -> bool:
        """Create table using schema from configuration"""
        try:
            if not self.schema:
                self.logger.error("No schema defined in configuration")
                return False
            
            # Use database method to create table from schema
            report_dict = {
                'id': self.report_id,
                'Schema': self.schema
            }
            
            success = self.db.create_table_from_schema(report_dict)
            
            if success:
                self.logger.info(f"Successfully created table {self.table_name}")
            else:
                self.logger.error(f"Failed to create table {self.table_name}")
            
            return success
            
        except Exception as e:
            self.logger.error(f"Error creating table: {str(e)}")
            return False

    def __del__(self):
        """Cleanup when object is destroyed"""
        if hasattr(self, 'driver') and self.driver:
            try:
                self.close_driver()
            except:
                pass