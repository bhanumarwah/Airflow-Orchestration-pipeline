from base_scraper import BaseScraper
import logging
from typing import Dict, Any, List, Optional, Union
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

logger = logging.getLogger(__name__)

class NREGAScraper(BaseScraper):
    def __init__(self, report_config: Dict[str, Any]):
        # Initialize base class first
        super().__init__(report_config)
        
        # Extract config from master table
        self.report_id = report_config['id']
        self.report_name = report_config['Report_name']
        self.report_url = report_config['Report_url']  # Store the report URL
        self.url = self.report_url  # Set the URL for BaseScraper
        self.level = report_config.get('Level', 'BLOCK').upper()
        self.table_name = report_config['table_name']
        self.schema = report_config['Schema']
        
        # Parse scraper config JSON - handle both html_parser and scraper_config fields
        config_json = report_config.get('scraper_config') or report_config.get('html_parser')
        if isinstance(config_json, str):
            self.scraper_config = json.loads(config_json)
        else:
            self.scraper_config = config_json or {}
            
        # Extract specific configurations
        self.column_mappings = self.scraper_config.get('column_mappings', {})
        self.table_identifier = self.scraper_config.get('table_identifier', {})
        self.skip_rows = self.scraper_config.get('skip_rows', 1)  # Default skip header row
        self.form_config = self.scraper_config.get('form_config', {})
        
        # Add needs_form flag
        if self.report_name == 'Agewise Registered and Employed Persons':
            self.needs_form = report_config.get('needs_form', True)
        else:
            self.needs_form = report_config.get('needs_form', False)
        
        self.db = Database()
        self.logger.info(f"Initialized scraper for report {self.report_id}: {self.report_name}")
        self.logger.info(f"Report URL: {self.url}")  # Log the URL for verification
        self.logger.info(f"Form submission needed: {self.needs_form}")

    def _load_config_from_db(self) -> None:
        """Load scraper configuration from database"""
        try:
            if not self.report_id:
                raise ValueError("Report ID not set")
                
            query = """
                SELECT 
                    "Report_name",
                    "Report_url",
                    "Level",
                    table_name,
                    "Schema",
                    html_parser
                FROM nrega_report_records
                WHERE id = %s
            """
            
            result = self.db.fetch_one(query, (self.report_id,))
            if not result:
                raise ValueError(f"No configuration found for report ID {self.report_id}")
                
            # Update instance variables with database values
            self.report_name = result['Report_name']
            self.url = result['Report_url']
            self.level = result.get('Level', 'BLOCK').upper()
            self.table_name = result['table_name']
            self.schema = result['Schema']
            
            # Parse scraper config
            config_json = result.get('html_parser')
            if isinstance(config_json, str):
                self.scraper_config = json.loads(config_json)
            else:
                self.scraper_config = config_json or {}
                
            # Update specific configurations
            self.column_mappings = self.scraper_config.get('column_mappings', {})
            self.table_identifier = self.scraper_config.get('table_identifier', {})
            self.skip_rows = self.scraper_config.get('skip_rows', 1)
            self.form_config = self.scraper_config.get('form_config', {})
            
            # Update needs_form flag
            self.needs_form = result.get('needs_form', False)
            
            self.logger.info(f"Successfully loaded configuration for report {self.report_id}")
            
        except Exception as e:
            self.log_error(f"Error loading configuration from database", e)
            raise
    def _is_demand_employment_report(self) -> bool:
        """Check if this is a demand employment report"""
        return 'demand_emp_demand.aspx' in self.url


    def scrape_data(self) -> bool:
        """Dynamic scraping method for district, block and panchayat levels"""
        try:
            # Log start of scraping
            self.logger.info(f"Starting scrape_data for report {self.report_id}")
            
            # Create table if it doesn't exist
            if not self.create_table_from_schema():
                self.logger.error("Failed to create table")
                return False

            # For district level, scrape directly from the URL
            if self.level == 'DISTRICT':
                self.logger.info("Processing DISTRICT level data")
                soup = self.get_page_content(self.url)
                if not soup:
                    self.logger.error("Failed to fetch initial page")
                    return False
                    
                data = self._extract_table_data(soup, self.url)
                if data:
                    return self.save_data(data)
                return False

            # Get initial page for block/panchayat levels
            self.logger.info(f"Fetching initial page from {self.url}")
            soup = self.get_page_content(self.url)
            if not soup:
                self.logger.error("Failed to fetch initial page")
                return False

            # Get district URLs
            district_urls = self.get_district_urls(soup)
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

        except Exception as e:
            self.logger.error(f"Error in scrape_data: {str(e)}")
            self.logger.error(traceback.format_exc())
            return False

    def _process_block_level(self, district_urls: List[Dict[str, str]]) -> bool:
        """Process data for block level"""
        try:
            total_blocks = 0
            for district in district_urls:
                try:
                    district_url = district['url']
                    district_name = district['name']
                    self.logger.info(f"Processing district: {district_name}")

                    # Get district page
                    district_soup = self.get_page_content(district_url)
                    if not district_soup:
                        continue

                    # Extract block data from district page
                    block_data = self._extract_table_data(district_soup, district_url)
                    if block_data:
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

                    # Get district page
                    district_soup = self.get_page_content(district_url)
                    if not district_soup:
                        continue

                    # Get block URLs
                    block_urls = self.get_block_urls(district_soup)
                    self.logger.info(f"Found {len(block_urls)} blocks for district {district_name}")

                    # Process each block
                    for block in block_urls:
                        try:
                            panchayat_data = self._process_block(block, district_name)
                            if panchayat_data:
                                total_panchayats += len(panchayat_data)
                                if not self.save_data(panchayat_data):
                                    self.logger.error(f"Failed to save data for block {block['name']}")
                                    continue
                                
                                self.logger.info(f"Processed {len(panchayat_data)} panchayats for block {block['name']}")
                            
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

    def get_district_urls(self, soup: BeautifulSoup) -> List[Dict[str, str]]:
        """Extract district URLs from the main page"""
        try:
            district_urls = []
            if self.report_name == 'FTO Status Report':
                # Special pattern for FTO report
                links = soup.find_all('a', href=re.compile(r'FTOReport\.aspx\?page=d.*district_code='))
            else:
                # Default pattern for other reports
                links = soup.find_all('a', href=re.compile(r'district_code='))
            
            self.logger.info(f"Found {len(links)} potential district links")
            
            for link in links:
                href = link.get('href', '')
                name = link.get_text(strip=True)
                
                if href:
                    full_url = urljoin(self.url, href)
                    district_urls.append({
                        'name': name,
                        'url': full_url
                    })
                    self.logger.debug(f"Added district: {name} - {full_url}")
            
            return district_urls
            
        except Exception as e:
            self.log_error("Error extracting district URLs", e)
            return []

    def get_block_urls(self, soup: BeautifulSoup) -> List[Dict[str, str]]:
        """Extract block URLs from district page"""
        try:
            block_urls = []
            
            # Special handling for avg_wage_paid report
            if 'avg_wage_paid.aspx' in self.url:
                links = soup.find_all('a', href=re.compile(r'avg_wage_paid\.aspx.*block_name='))
            else:
                # Default pattern for other reports
                links = soup.find_all('a', href=re.compile(r'block_code='))
            
            self.logger.info(f"Found {len(links)} potential block links")
            
            for link in links:
                href = link.get('href', '')
                name = link.get_text(strip=True)
                
                if href:
                    full_url = urljoin(self.url, href)
                    block_urls.append({
                        'name': name,
                        'url': full_url
                    })
                    self.logger.debug(f"Added block: {name} - {full_url}")
            
            return block_urls
            
        except Exception as e:
            self.log_error("Error extracting block URLs", e)
            return []

    def _process_district(self, district: Union[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Process district based on configured level"""
        district_data = []
        
        try:
            # Handle both URL string and dictionary inputs
            if isinstance(district, str):
                district_url = district
                district_info = self._extract_district_info(district_url)
            else:
                district_url = district['url']
                district_info = {
                    'district_name': district['name'],
                    'district_code': district.get('code', '')
                }
            
            if self.level == 'BLOCK':
                # For block level, extract data directly from district page
                soup = self.get_page_content(district_url)
                if soup:
                    data = self._extract_table_data(soup, district_url)
                    for row in data:
                        row.update(district_info)
                    district_data.extend(data)
                    
            elif self.level == 'GRAMPANCHAYAT':
                # For panchayat level, get block URLs first
                block_urls = self.get_block_urls(district_url)
                for block_url in block_urls:
                    try:
                        block_info = self._extract_block_info(block_url)
                        soup = self.get_page_content(block_url)
                        if self.form_config:
                            soup = self._handle_form_submission(block_url, soup)
                        
                        if soup:
                            data = self._extract_table_data(soup, block_url)
                            for row in data:
                                row.update(district_info)
                                row.update(block_info)
                            district_data.extend(data)
                            
                    except Exception as e:
                        self.log_error(f"Error processing block {block_url}", e)
                        continue
                        
                    time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                    
            return district_data

        except Exception as e:
            self.log_error(f"Error processing district {district}", e)
            return []

    def _extract_district_info(self, url: str) -> Dict[str, str]:
        """Extract district information from URL parameters"""
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        return {
            'state_name': params.get('state_name', [''])[0],
            'state_code': params.get('state_code', [''])[0],
            'district_name': params.get('district_name', [''])[0],
            'district_code': params.get('district_code', [''])[0]
        }

    def _extract_block_info(self, url: str) -> Dict[str, str]:
        """Extract block information from URL parameters"""
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        return {
            'block_name': params.get('block_name', [''])[0],
            'block_code': params.get('block_code', [''])[0]
        }

    def update_report_status(self, status: str, message: str = None) -> None:
        """Update report status in database"""
        try:
            self.db.update_report_status(self.report_id, status, message)
            self.logger.info(f"Updated report {self.report_id} status to: {status}")
        except Exception as e:
            self.logger.error(f"Failed to update report status: {e}")

    def get_page_content(self, url: str, params=None) -> Optional[BeautifulSoup]:
        """Get page content with proper error handling and form submission"""
        try:
            self.logger.info(f"Fetching URL: {url}")
            
            # Initial GET request
            response = self.session.get(url, params=params, verify=False)
            response.raise_for_status()
            initial_soup = BeautifulSoup(response.text, 'html.parser')
            
            # Check if form submission is needed based on html_parser configuration OR for specific reports
            needs_form_submit = (
                self.scraper_config.get('form_config') and self.scraper_config.get('requires_form_submit')
            ) or (
                self.report_name == 'Agewise Registered and Employed Persons'  # Always submit form for this report
            )
            
            if needs_form_submit:
                self.logger.info(f"Form submission needed for report: {self.report_name}")
                
                if self.report_name == 'Agewise Registered and Employed Persons':
                    # Use the enhanced form submission method for Agewise report
                    return self._handle_form_submission(url, initial_soup)
                else:
                    # Use the original form submission logic for other reports
                    form_data = self.scraper_config['form_config'].get('form_data', {}).copy()
                    
                    # Get the required hidden fields
                    for field in ['__VIEWSTATE', '__VIEWSTATEGENERATOR', '__EVENTVALIDATION']:
                        field_element = initial_soup.find('input', {'name': field})
                        if field_element:
                            form_data[field] = field_element.get('value', '')
                    
                    # Make POST request
                    response = self.session.post(
                        url,
                        data=form_data,
                        headers={'Content-Type': 'application/x-www-form-urlencoded'}
                    )
                    return BeautifulSoup(response.content, 'html.parser')
            else:
                # If no form submission needed, return initial soup
                return initial_soup
            
        except Exception as e:
            self.logger.error(f"Error fetching page {url}: {str(e)}")
            self.logger.error(traceback.format_exc())
            return None
    
    
    # def get_page_content(self, url: str, params=None) -> Optional[BeautifulSoup]:
    #     """Get page content with proper error handling and form submission"""
    #     try:
    #         self.logger.info(f"Fetching URL: {url}")
            
    #         # Initial GET request
    #         response = self.session.get(url, params=params, verify=False)
    #         response.raise_for_status()
    #         initial_soup = BeautifulSoup(response.text, 'html.parser')
            
    #         # Check if form submission is needed based on html_parser configuration
    #         if self.scraper_config.get('form_config') and self.scraper_config.get('requires_form_submit'):
    #             # Get form data from configuration
    #             form_data = self.scraper_config['form_config'].get('form_data', {}).copy()
                
    #             # Get the required hidden fields
    #             for field in ['__VIEWSTATE', '__VIEWSTATEGENERATOR', '__EVENTVALIDATION']:
    #                 field_element = initial_soup.find('input', {'name': field})
    #                 if field_element:
    #                     form_data[field] = field_element.get('value', '')
                
    #             # Make POST request
    #             response = self.session.post(
    #                 url,
    #                 data=form_data,
    #                 headers={'Content-Type': 'application/x-www-form-urlencoded'}
    #             )
    #             return BeautifulSoup(response.content, 'html.parser')
    #         else:
    #             # If no form submission needed, return initial soup
    #             return initial_soup
            
    #     except Exception as e:
    #         self.logger.error(f"Error fetching page {url}: {str(e)}")
    #         self.logger.error(traceback.format_exc())
    #         return None

    def get_block_data(self, block_url: str) -> List[Dict[str, Any]]:
        """Get data from block page"""
        try:
            soup = self.get_page_content(block_url)
            if not soup:
                return []

            return self._extract_table_data(soup, block_url)

        except Exception as e:
            self.log_error(f"Error getting block data for {block_url}", e)
            return []

    def get_panchayat_data(self, block_url: str) -> List[Dict[str, Any]]:
        """Get panchayat level data"""
        try:
            # Get initial page
            soup = self.get_page_content(block_url)
            if not soup:
                return []

            # Check for and handle form if present
            form = soup.find('form', {'id': 'form1'})
            if form:
                soup = self._handle_form_submission(block_url, soup)
                if not soup:
                    return []

            return self._extract_table_data(soup, block_url)

        except Exception as e:
            self.log_error(f"Error getting panchayat data for {block_url}", e)
            return []

    def _extract_table_data(self, soup: BeautifulSoup, url: str) -> List[Dict[str, Any]]:
        """Enhanced table data extraction with conditional handling for demand_emp_demand.aspx"""
        try:
            # Special handling for demand employment report
            if self._is_demand_employment_report():
                return self._extract_demand_employment_data(soup, url)
            
            # Original logic for other reports
            second_table_reports = [
                'average wage paid report',
                'mandays generated by pmay-g houses',
                'gp with no employment',
            ]
            
            use_second_table = self.report_name.lower() in second_table_reports
            
            # Special handling for mahila_mate report
            if self.report_name.lower() == 'mahila mate report':
                tables = soup.find_all('table', {'class': 'table table-bordered table-striped table-condensed table-hover'})
            else:
                tables = soup.find_all('table', self.table_identifier)
            
            if not tables:
                self.logger.error("Could not find data table")
                return []

            # Select appropriate table
            if use_second_table:
                if len(tables) < 2:
                    self.logger.error("Could not find second table for report that requires it")
                    return []
                table = tables[1]
            else:
                table = tables[0]

            # Debug logging
            self.logger.info(f"Processing report: {self.report_name}")
            self.logger.info(f"Using table index: {'1' if use_second_table else '0'}")

            data = []
            rows = table.find_all('tr')[self.skip_rows:]

            # Check if this is the Delay Monitoring Dashboard report
            is_delay_monitoring = self.report_name.lower() == 'dashboard for delay monitoring system'
            
            for row in rows:
                cells = row.find_all('td')
                
                if len(cells) < len(self.column_mappings):
                    continue
                    
                row_text = cells[1].text.strip().lower() if len(cells) > 1 else ""
                if 'total' in row_text:
                    continue

                # Extract financial year from URL
                parsed_url = urlparse(url)
                params = parse_qs(parsed_url.query)
                financial_year = params.get('fin_year', [''])[0]

                # If not found in URL, try to get from current URL or calculate
                if not financial_year:
                    parsed_report_url = urlparse(self.report_url)
                    report_params = parse_qs(parsed_report_url.query)
                    financial_year = report_params.get('fin_year', [''])[0]
                    
                    # If still not found, use current financial year
                    if not financial_year:
                        current_date = datetime.now()
                        if current_date.month <= 3:
                            financial_year = f"{current_date.year-1}-{current_date.year}"
                        else:
                            financial_year = f"{current_date.year}-{current_date.year+1}"

                # Different initialization based on level
                if self.level == 'DISTRICT':
                    row_data = {
                        'state_name': params.get('state_name', [''])[0],
                        'state_code': params.get('state_code', [''])[0],
                        'district_name': params.get('district_name', [''])[0],
                        'financial_year': financial_year
                    }
                elif self.level == 'BLOCK':
                    row_data = {
                        'state_name': params.get('state_name', [''])[0],
                        'state_code': params.get('state_code', [''])[0],
                        'district_name': params.get('district_name', [''])[0],
                        'district_code': params.get('district_code', [''])[0],
                        'block_name': params.get('block_name', [''])[0],
                        'financial_year': financial_year
                    }
                else:  # PANCHAYAT level
                    row_data = {
                        'state_name': params.get('state_name', [''])[0],
                        'state_code': params.get('state_code', [''])[0],
                        'district_name': params.get('district_name', [''])[0],
                        'district_code': params.get('district_code', [''])[0],
                        'block_name': params.get('block_name', [''])[0],
                        'block_code': params.get('block_code', [''])[0],
                        'financial_year': financial_year
                    }

                # Extract data from cells
                for col_idx, cell in enumerate(cells):
                    str_idx = str(col_idx)
                    if str_idx in self.column_mappings:
                        col_config = self.column_mappings[str_idx]
                        col_name = col_config.get('name')
                        col_type = col_config.get('type', 'string')
                        
                        if is_delay_monitoring and col_idx >= 2:
                            anchor = cell.find('a')
                            value = anchor.text.strip() if anchor else cell.text.strip()
                        else:
                            value = cell.text.strip()
                        
                        if col_type == 'integer':
                            value = self.convert_to_int(value)
                        elif col_type == 'float':
                            value = self.convert_to_float(value)
                        
                        row_data[col_name] = value

                row_data['created_at'] = datetime.now()
                data.append(row_data)

            return data

        except Exception as e:
            self.log_error(f"Error extracting table data from {url}", e)
            return []
    
    def _extract_demand_employment_data(self, soup: BeautifulSoup, url: str) -> List[Dict[str, Any]]:
        """Special extraction method for demand_emp_demand.aspx pages"""
        try:
            self.logger.info("Processing demand employment report with special handling")
            
            # Find all tables on the page
            all_tables = soup.find_all('table')
            self.logger.info(f"Found {len(all_tables)} tables on demand employment page")
            
            # Log table information for debugging
            for i, table in enumerate(all_tables):
                rows = table.find_all('tr')
                self.logger.info(f"Table {i}: {len(rows)} rows, attributes: {table.attrs}")
                
                # Log first row content to understand structure
                if rows:
                    first_row_cells = rows[0].find_all(['td', 'th'])
                    first_row_text = ' '.join([cell.get_text().strip() for cell in first_row_cells])
                    self.logger.info(f"Table {i} first row: {first_row_text[:100]}")
            
            # Strategy 1: Try to find table with the configured identifier
            target_table = None
            if self.table_identifier:
                target_table = soup.find('table', self.table_identifier)
                if target_table:
                    self.logger.info("Found table using configured identifier")
            
            # Strategy 2: Look for tables with common data patterns
            if not target_table:
                self.logger.info("Trying to find data table by content patterns")
                
                for i, table in enumerate(all_tables):
                    rows = table.find_all('tr')
                    if len(rows) < 2:  # Skip tables with no data
                        continue
                    
                    # Check if this table has data-like content
                    first_data_row = None
                    for row in rows[1:]:  # Skip header row
                        cells = row.find_all('td')
                        if len(cells) >= 3:  # Minimum columns for meaningful data
                            first_data_row = row
                            break
                    
                    if first_data_row:
                        cells = first_data_row.find_all('td')
                        # Check if cells contain numeric data (typical for employment reports)
                        numeric_count = 0
                        for cell in cells:
                            text = cell.get_text().strip()
                            if text.isdigit() or (text.replace(',', '').replace('.', '').isdigit()):
                                numeric_count += 1
                        
                        # If more than half the cells are numeric, likely a data table
                        if numeric_count >= len(cells) // 2:
                            target_table = table
                            self.logger.info(f"Selected table {i} based on numeric content pattern")
                            break
            
            # Strategy 3: Use the largest table if still not found
            if not target_table and all_tables:
                largest_table = max(all_tables, key=lambda t: len(t.find_all('tr')))
                if len(largest_table.find_all('tr')) > 2:  # At least header + 2 data rows
                    target_table = largest_table
                    self.logger.info("Using largest table as fallback")
            
            if not target_table:
                self.logger.error("Could not find any suitable data table")
                return []
            
            # Process the selected table
            return self._process_demand_employment_table(target_table, url)
            
        except Exception as e:
            self.logger.error(f"Error extracting demand employment data: {str(e)}")
            self.logger.error(traceback.format_exc())
            return []

    def _process_demand_employment_table(self, table, url: str) -> List[Dict[str, Any]]:
        """Process table rows for demand employment report"""
        try:
            data = []
            all_rows = table.find_all('tr')
            self.logger.info(f"Processing demand employment table with {len(all_rows)} rows")
            
            # Skip header rows (use configured skip_rows or default to 1)
            skip_rows = max(1, self.skip_rows)  # At least skip 1 row for header
            
            if len(all_rows) <= skip_rows:
                self.logger.warning(f"Table has only {len(all_rows)} rows, but need to skip {skip_rows}")
                return []
            
            data_rows = all_rows[skip_rows:]
            self.logger.info(f"Processing {len(data_rows)} data rows")
            
            # Extract URL parameters
            parsed_url = urlparse(url)
            params = parse_qs(parsed_url.query)
            
            # Get financial year from URL
            financial_year = params.get('fin_year', [''])[0] or params.get('fin', [''])[0]
            if not financial_year:
                # Fallback to current financial year
                current_date = datetime.now()
                if current_date.month <= 3:
                    financial_year = f"{current_date.year-1}-{current_date.year}"
                else:
                    financial_year = f"{current_date.year}-{current_date.year+1}"
            
            self.logger.info(f"Using financial year: {financial_year}")
            
            processed_count = 0
            for row_idx, row in enumerate(data_rows):
                try:
                    cells = row.find_all('td')
                    
                    # Log first few rows for debugging
                    if row_idx < 3:
                        cell_texts = [cell.get_text().strip() for cell in cells]
                        self.logger.info(f"Row {row_idx}: {len(cells)} cells - {cell_texts[:5]}")
                    
                    # Skip rows with insufficient cells
                    expected_cols = len(self.column_mappings) if self.column_mappings else 3
                    if len(cells) < expected_cols:
                        if row_idx < 5:  # Only log for first few rows
                            self.logger.warning(f"Row {row_idx} has only {len(cells)} cells, expected {expected_cols}")
                        continue
                    
                    # Skip empty rows or total rows
                    if not cells or not any(cell.get_text().strip() for cell in cells):
                        continue
                    
                    first_cell_text = cells[0].get_text().strip().lower()
                    if 'total' in first_cell_text and first_cell_text != 'total':
                        continue
                    
                    # Build row data based on level
                    row_data = self._build_demand_employment_row_data(params, financial_year)
                    
                    # Extract cell data using column mappings
                    if self.column_mappings:
                        for col_idx, cell in enumerate(cells):
                            str_idx = str(col_idx)
                            if str_idx in self.column_mappings:
                                col_config = self.column_mappings[str_idx]
                                col_name = col_config.get('name')
                                col_type = col_config.get('type', 'string')
                                
                                value = cell.get_text().strip()
                                
                                # Convert based on type
                                if col_type == 'integer':
                                    value = self.convert_to_int(value)
                                elif col_type == 'float':
                                    value = self.convert_to_float(value)
                                
                                row_data[col_name] = value
                    else:
                        # Fallback: if no column mappings, create generic column names
                        for col_idx, cell in enumerate(cells):
                            row_data[f'column_{col_idx}'] = cell.get_text().strip()
                    
                    row_data['created_at'] = datetime.now()
                    data.append(row_data)
                    processed_count += 1
                    
                except Exception as e:
                    self.logger.error(f"Error processing row {row_idx}: {e}")
                    continue
            
            self.logger.info(f"Successfully processed {processed_count} rows from demand employment table")
            return data
            
        except Exception as e:
            self.logger.error(f"Error processing demand employment table: {str(e)}")
            return []

    def _build_demand_employment_row_data(self, params: dict, financial_year: str) -> dict:
        """Build base row data for demand employment report"""
        base_data = {
            'state_name': params.get('state_name', [''])[0],
            'state_code': params.get('state_code', [''])[0],
            'financial_year': financial_year
        }
        
        # Add level-specific fields
        if self.level == 'DISTRICT':
            base_data.update({
                'district_name': params.get('district_name', [''])[0],
                'district_code': params.get('district_code', [''])[0],
            })
        elif self.level == 'BLOCK':
            base_data.update({
                'district_name': params.get('district_name', [''])[0],
                'district_code': params.get('district_code', [''])[0],
                'block_name': params.get('block_name', [''])[0],
                'block_code': params.get('block_code', [''])[0],
            })
        elif self.level == 'PANCHAYAT':
            base_data.update({
                'district_name': params.get('district_name', [''])[0],
                'district_code': params.get('district_code', [''])[0],
                'block_name': params.get('block_name', [''])[0],
                'block_code': params.get('block_code', [''])[0],
                'panchayat_name': params.get('panchayat_name', [''])[0],
                'panchayat_code': params.get('panchayat_code', [''])[0],
            })
        
        return base_data

    def get_page_content(self, url: str, params=None) -> Optional[BeautifulSoup]:
        """Enhanced get_page_content with special handling for demand_emp_demand.aspx"""
        try:
            self.logger.info(f"Fetching URL: {url}")
            
            # Special handling for demand employment pages
            if self._is_demand_employment_report():
                return self._get_demand_employment_page_content(url, params)
            
            # Original logic for other reports
            # Initial GET request
            response = self.session.get(url, params=params, verify=False)
            response.raise_for_status()
            initial_soup = BeautifulSoup(response.text, 'html.parser')
            
            # Check if form submission is needed based on html_parser configuration OR for specific reports
            needs_form_submit = (
                self.scraper_config.get('form_config') and self.scraper_config.get('requires_form_submit')
            ) or (
                self.report_name == 'Agewise Registered and Employed Persons'  # Always submit form for this report
            )
            
            if needs_form_submit:
                self.logger.info(f"Form submission needed for report: {self.report_name}")
                
                if self.report_name == 'Agewise Registered and Employed Persons':
                    # Use the enhanced form submission method for Agewise report
                    return self._handle_form_submission(url, initial_soup)
                else:
                    # Use the original form submission logic for other reports
                    form_data = self.scraper_config['form_config'].get('form_data', {}).copy()
                    
                    # Get the required hidden fields
                    for field in ['__VIEWSTATE', '__VIEWSTATEGENERATOR', '__EVENTVALIDATION']:
                        field_element = initial_soup.find('input', {'name': field})
                        if field_element:
                            form_data[field] = field_element.get('value', '')
                    
                    # Make POST request
                    response = self.session.post(
                        url,
                        data=form_data,
                        headers={'Content-Type': 'application/x-www-form-urlencoded'}
                    )
                    return BeautifulSoup(response.content, 'html.parser')
            else:
                # If no form submission needed, return initial soup
                return initial_soup
            
        except Exception as e:
            self.logger.error(f"Error fetching page {url}: {str(e)}")
            self.logger.error(traceback.format_exc())
            return None

    def _get_demand_employment_page_content(self, url: str, params=None) -> Optional[BeautifulSoup]:
        """Special page content handling for demand employment pages"""
        try:
            self.logger.info("Fetching demand employment page with special handling")
            
            # Add additional headers that might be required
            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.5',
                'Accept-Encoding': 'gzip, deflate',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
            }
            
            # Make request with retry logic
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    response = self.session.get(
                        url, 
                        params=params, 
                        headers=headers,
                        verify=False, 
                        timeout=30,
                        allow_redirects=True
                    )
                    
                    self.logger.info(f"Response status: {response.status_code}")
                    self.logger.info(f"Response URL: {response.url}")
                    
                    response.raise_for_status()
                    
                    # Check if we got redirected to an error page
                    if 'error' in response.url.lower() or response.status_code != 200:
                        raise requests.RequestException(f"Got error response: {response.status_code}")
                    
                    soup = BeautifulSoup(response.text, 'html.parser')
                    
                    # Validate that we got a page with tables
                    tables = soup.find_all('table')
                    self.logger.info(f"Found {len(tables)} tables on demand employment page")
                    
                    if len(tables) == 0:
                        self.logger.warning("No tables found - page might not have loaded correctly")
                        if attempt < max_retries - 1:
                            self.logger.info(f"Retrying... (attempt {attempt + 2}/{max_retries})")
                            time.sleep(2)
                            continue
                    
                    return soup
                    
                except Exception as e:
                    self.logger.error(f"Attempt {attempt + 1} failed: {str(e)}")
                    if attempt < max_retries - 1:
                        time.sleep(2)
                        continue
                    else:
                        raise
            
            return None
            
        except Exception as e:
            self.logger.error(f"Error fetching demand employment page: {str(e)}")
            self.logger.error(traceback.format_exc())
            return None
    
    # def _extract_table_data(self, soup: BeautifulSoup, url: str) -> List[Dict[str, Any]]:
    #     try:
    #         # Define reports that need second table
    #         second_table_reports = [
    #             'average wage paid report',
    #             'mandays generated by pmay-g houses',
    #             'gp with no employment',
    #         ]
            
    #         use_second_table = self.report_name.lower() in second_table_reports
            
    #         # Special handling for mahila_mate report
    #         if self.report_name.lower() == 'mahila mate report':
    #             tables = soup.find_all('table', {'class': 'table table-bordered table-striped table-condensed table-hover'})
    #         else:
    #             tables = soup.find_all('table', self.table_identifier)
            
    #         if not tables:
    #             self.logger.error("Could not find data table")
    #             return []
    #         # print("=====================================================",tables)


    #         # Select appropriate table
    #         if use_second_table:
    #             if len(tables) < 2:
    #                 self.logger.error("Could not find second table for report that requires it")
    #                 return []
    #             table = tables[1]
    #         else:
    #             table = tables[0]

    #         # Debug logging
    #         self.logger.info(f"Processing report: {self.report_name}")
    #         self.logger.info(f"Using table index: {'1' if use_second_table else '0'}")

    #         data = []
    #         rows = table.find_all('tr')[self.skip_rows:]
    #         #print("============================",rows)

    #         # Check if this is the Delay Monitoring Dashboard report
    #         is_delay_monitoring = self.report_name.lower() == 'dashboard for delay monitoring system'
            
    #         for row in rows:
    #             cells = row.find_all('td')
    #             # print("---------------------------------",cells)
                
    #             if len(cells) < len(self.column_mappings):
    #                 continue
                    
    #             row_text = cells[1].text.strip().lower() if len(cells) > 1 else ""
    #             if 'total' in row_text:
    #                 continue

    #             # # Initialize row data with URL parameters based on level
    #             # parsed_url = urlparse(url)
    #             # params = parse_qs(parsed_url.query)
                
    #             # # Different initialization based on level
    #             # if self.level == 'DISTRICT':
    #             #     row_data = {
    #             #         'state_name': params.get('state_name', [''])[0],
    #             #         'state_code': params.get('state_code', [''])[0],
    #             #         'district_name': params.get('district_name', [''])[0],
    #             #         # 'district_code': params.get('district_code', [''])[0],
    #             #     }
    #             # elif self.level == 'BLOCK':
    #             #     row_data = {
    #             #         'state_name': params.get('state_name', [''])[0],
    #             #         'state_code': params.get('state_code', [''])[0],
    #             #         'district_name': params.get('district_name', [''])[0],
    #             #         'district_code': params.get('district_code', [''])[0],
    #             #         'block_name': params.get('block_name', [''])[0],
    #             #     }
    #             # else:  # PANCHAYAT level
    #             #     row_data = {
    #             #         'state_name': params.get('state_name', [''])[0],
    #             #         'state_code': params.get('state_code', [''])[0],
    #             #         'district_name': params.get('district_name', [''])[0],
    #             #         'district_code': params.get('district_code', [''])[0],
    #             #         'block_name': params.get('block_name', [''])[0],
    #             #         'block_code': params.get('block_code', [''])[0],
    #             #     }



    #             # Extract financial year from URL
    #             parsed_url = urlparse(url)
    #             params = parse_qs(parsed_url.query)
    #             financial_year = params.get('fin_year', [''])[0]

    #             # If not found in URL, try to get from current URL or calculate
    #             if not financial_year:
    #                 parsed_report_url = urlparse(self.report_url)
    #                 report_params = parse_qs(parsed_report_url.query)
    #                 financial_year = report_params.get('fin_year', [''])[0]
                    
    #                 # If still not found, use current financial year
    #                 if not financial_year:
    #                     current_date = datetime.now()
    #                     if current_date.month <= 3:
    #                         financial_year = f"{current_date.year-1}-{current_date.year}"
    #                     else:
    #                         financial_year = f"{current_date.year}-{current_date.year+1}"

    #             # Different initialization based on level
    #             if self.level == 'DISTRICT':
    #                 row_data = {
    #                     'state_name': params.get('state_name', [''])[0],
    #                     'state_code': params.get('state_code', [''])[0],
    #                     'district_name': params.get('district_name', [''])[0],
    #                     # 'district_code': params.get('district_code', [''])[0],
    #                     'financial_year': financial_year  # Add financial year here
    #                 }
    #             elif self.level == 'BLOCK':
    #                 row_data = {
    #                     'state_name': params.get('state_name', [''])[0],
    #                     'state_code': params.get('state_code', [''])[0],
    #                     'district_name': params.get('district_name', [''])[0],
    #                     'district_code': params.get('district_code', [''])[0],
    #                     'block_name': params.get('block_name', [''])[0],
    #                     'financial_year': financial_year  # Add financial year here
    #                 }
    #             else:  # PANCHAYAT level
    #                 row_data = {
    #                     'state_name': params.get('state_name', [''])[0],
    #                     'state_code': params.get('state_code', [''])[0],
    #                     'district_name': params.get('district_name', [''])[0],
    #                     'district_code': params.get('district_code', [''])[0],
    #                     'block_name': params.get('block_name', [''])[0],
    #                     'block_code': params.get('block_code', [''])[0],
    #                     'financial_year': financial_year  # Add financial year here
    #                 }

    #             # Extract data from cells
    #             for col_idx, cell in enumerate(cells):
    #                 str_idx = str(col_idx)
    #                 if str_idx in self.column_mappings:
    #                     col_config = self.column_mappings[str_idx]
    #                     col_name = col_config.get('name')
    #                     col_type = col_config.get('type', 'string')
                        
    #                     if is_delay_monitoring and col_idx >= 2:
    #                         anchor = cell.find('a')
    #                         value = anchor.text.strip() if anchor else cell.text.strip()
    #                     else:
    #                         value = cell.text.strip()
                        
    #                     if col_type == 'integer':
    #                         value = self.convert_to_int(value)
    #                     elif col_type == 'float':
    #                         value = self.convert_to_float(value)
                        
    #                     row_data[col_name] = value

    #             row_data['created_at'] = datetime.now()
    #             data.append(row_data)

    #         return data

    #     except Exception as e:
    #         self.log_error(f"Error extracting table data from {url}", e)
    #         return []

    def _handle_form_submission(self, url: str, soup: BeautifulSoup) -> Optional[BeautifulSoup]:
        """Handle form submission if present"""
        try:
            form = soup.find('form', {'id': 'form1'})
            if not form:
                self.logger.warning("No form found on page")
                return soup

            # Get form fields
            form_fields = {}
            
            # Get all input fields (hidden and visible)
            for input_tag in form.find_all('input'):
                if 'name' in input_tag.attrs:
                    form_fields[input_tag['name']] = input_tag.get('value', '')

            # Add any specific form configuration from scraper_config
            if self.form_config:
                form_fields.update(self.form_config)
                
            # Special handling for Agewise Registered and Employed Persons report - select "In Numbers" radio button
            if self.report_name == 'Agewise Registered and Employed Persons':
                self.logger.info("Processing Agewise Registered and Employed Persons report")
                
                # Debug: Log all radio buttons on the page
                all_radio_buttons = soup.find_all('input', {'type': 'radio'})
                self.logger.info(f"Found {len(all_radio_buttons)} total radio buttons on page")
                
                for i, rb in enumerate(all_radio_buttons):
                    self.logger.info(f"Radio {i}: name='{rb.get('name')}', value='{rb.get('value')}', id='{rb.get('id')}'")
                
                # Find the "In Numbers" radio button by searching for labels
                radio_buttons = soup.find_all('input', {'type': 'radio', 'name': 'rblView'})
                in_numbers_value = None
                
                self.logger.info(f"Found {len(radio_buttons)} rblView radio button options")
                
                for rb in radio_buttons:
                    rb_value = rb.get('value', '')
                    rb_id = rb.get('id', '')
                    self.logger.info(f"Processing radio button: value='{rb_value}', id='{rb_id}'")
                    
                    # Try to find associated label
                    if rb_id:
                        label = soup.find('label', {'for': rb_id})
                        if label:
                            label_text = label.get_text(strip=True)
                            self.logger.info(f"Found label for {rb_id}: '{label_text}'")
                            
                            if 'number' in label_text.lower() or 'in numbers' in label_text.lower():
                                in_numbers_value = rb_value
                                self.logger.info(f"Found 'In Numbers' radio button with value: {in_numbers_value}")
                                break
                        else:
                            # Try to find nearby text that might indicate this is the numbers option
                            parent = rb.parent
                            if parent:
                                nearby_text = parent.get_text(strip=True)
                                self.logger.info(f"Nearby text for {rb_id}: '{nearby_text}'")
                                if 'number' in nearby_text.lower():
                                    in_numbers_value = rb_value
                                    self.logger.info(f"Found 'In Numbers' radio button by nearby text: {in_numbers_value}")
                                    break
                
                # If not found by label, try common patterns
                if not in_numbers_value:
                    self.logger.warning("Could not find 'In Numbers' radio button by label, trying common patterns")
                    # Try the first radio button (often the "In Numbers" option)
                    if radio_buttons:
                        in_numbers_value = radio_buttons[0].get('value', 'ContentPlaceHolder1_RadioButtonList1_0')
                        self.logger.info(f"Using first radio button value: {in_numbers_value}")
                    else:
                        # Final fallback
                        in_numbers_value = 'ContentPlaceHolder1_RadioButtonList1_0'
                        self.logger.info("Using hardcoded fallback value for 'In Numbers' radio button")
                
                # Set the radio button value
                form_fields['rblView'] = in_numbers_value
                self.logger.info(f"Set rblView to: {in_numbers_value}")
                
                # Also ensure the radio button name appears in the form data
                if 'rblView' not in form_fields:
                    form_fields['rblView'] = in_numbers_value
                
                # Debug: Log final form fields
                self.logger.info("Final form fields for Agewise report:")
                for field, value in form_fields.items():
                    if len(str(value)) > 50:
                        self.logger.info(f"  {field}: {str(value)[:50]}...")
                    else:
                        self.logger.info(f"  {field}: {value}")

            # Log form submission details
            self.logger.info(f"Submitting form to URL: {url}")

            # Submit form
            response = self.session.post(
                url,
                data=form_fields,
                headers={'Referer': url},
                verify=False
            )
            response.raise_for_status()
            
            result_soup = BeautifulSoup(response.text, 'html.parser')
            
            # Debug: Check if the form submission worked by looking for indicators
            if self.report_name == 'Agewise Registered and Employed Persons':
                # Look for table or data that indicates successful form submission
                tables = result_soup.find_all('table')
                self.logger.info(f"After form submission, found {len(tables)} tables")
                
                # Look for any text that might indicate we got numbers vs percentages
                page_text = result_soup.get_text()
                if '%' in page_text:
                    self.logger.warning("Page still contains percentage symbols - form submission may not have worked")
                else:
                    self.logger.info("No percentage symbols found - form submission likely successful")
            
            return result_soup

        except Exception as e:
            self.log_error(f"Error in form submission for {url}", e)
            return None
    
    def _handle_agewise_form_submission(self, url: str, soup: BeautifulSoup) -> Optional[BeautifulSoup]:
        """
        Fixed form submission handler for Agewise Registered and Employed Persons report
        """
        try:
            self.logger.info("Processing Agewise Registered and Employed Persons report - selecting 'In Numbers' option")
            
            # Find the form
            form = soup.find('form', {'id': 'form1'})
            if not form:
                self.logger.error("No form found on page")
                return soup

            # Extract all form fields including hidden ones
            form_fields = {}
            
            # Get all input fields (hidden, text, etc.)
            for input_tag in form.find_all('input'):
                if 'name' in input_tag.attrs:
                    form_fields[input_tag['name']] = input_tag.get('value', '')

            # Get select fields
            for select_tag in form.find_all('select'):
                if 'name' in select_tag.attrs:
                    selected_option = select_tag.find('option', selected=True)
                    if selected_option:
                        form_fields[select_tag['name']] = selected_option.get('value', '')
                    else:
                        first_option = select_tag.find('option')
                        if first_option:
                            form_fields[select_tag['name']] = first_option.get('value', '')

            # Find radio buttons - look for all possible names
            radio_buttons = soup.find_all('input', {'type': 'radio'})
            self.logger.info(f"Found {len(radio_buttons)} total radio buttons on page")
            
            # Debug: Log all radio buttons
            for i, rb in enumerate(radio_buttons):
                rb_name = rb.get('name', '')
                rb_value = rb.get('value', '')
                rb_id = rb.get('id', '')
                self.logger.info(f"Radio {i}: name='{rb_name}', value='{rb_value}', id='{rb_id}'")
            
            # Find the radio button group for view selection
            target_radio_name = None
            target_radio_value = None
            
            # Look for radio buttons that control the view (numbers vs percentage)
            for rb in radio_buttons:
                rb_name = rb.get('name', '')
                rb_id = rb.get('id', '')
                rb_value = rb.get('value', '')
                
                # Check if this looks like a view control radio button
                if any(keyword in rb_name.lower() for keyword in ['radiobutton', 'rbl', 'view']) or \
                any(keyword in rb_id.lower() for keyword in ['radiobutton', 'rbl', 'view']):
                    
                    # Find the label for this radio button
                    label_text = ""
                    if rb_id:
                        label = soup.find('label', {'for': rb_id})
                        if label:
                            label_text = label.get_text(strip=True).lower()
                            self.logger.info(f"Found label for {rb_id}: '{label_text}'")
                    
                    # If no direct label, check nearby text
                    if not label_text:
                        parent = rb.parent
                        if parent:
                            # Get all text after the radio button
                            parent_html = str(parent)
                            rb_html = str(rb)
                            if rb_html in parent_html:
                                after_rb = parent_html.split(rb_html, 1)[1]
                                after_soup = BeautifulSoup(after_rb, 'html.parser')
                                nearby_text = after_soup.get_text(strip=True)
                                # Take first meaningful text (usually the label)
                                lines = [line.strip() for line in nearby_text.split('\n') if line.strip()]
                                if lines:
                                    label_text = lines[0].lower()
                                    self.logger.info(f"Found nearby text for {rb_id}: '{label_text}'")
                    
                    # Check if this is the "In Numbers" option
                    if any(keyword in label_text for keyword in ['number', 'numbers', 'in numbers']):
                        target_radio_name = rb_name
                        target_radio_value = rb_value
                        self.logger.info(f"Found 'In Numbers' radio button: name='{rb_name}', value='{rb_value}'")
                        break
            
            # If not found by label, try pattern matching on IDs
            if not target_radio_name:
                self.logger.warning("Could not find 'In Numbers' by label, trying ID patterns")
                
                # Look for radio buttons with IDs ending in _1 (often "In Numbers")
                # or containing "number" patterns
                for rb in radio_buttons:
                    rb_name = rb.get('name', '')
                    rb_id = rb.get('id', '')
                    rb_value = rb.get('value', '')
                    
                    # Pattern 1: ID ending with _1 is often "In Numbers"
                    if rb_id.endswith('_1'):
                        target_radio_name = rb_name
                        target_radio_value = rb_value
                        self.logger.info(f"Using radio button with ID ending in _1: name='{rb_name}', value='{rb_value}'")
                        break
                    
                    # Pattern 2: Value is '1' and name contains RadioButton
                    if rb_value == '1' and 'radiobutton' in rb_name.lower():
                        target_radio_name = rb_name
                        target_radio_value = rb_value
                        self.logger.info(f"Using radio button with value '1': name='{rb_name}', value='{rb_value}'")
                        break
            
            # Final fallback - use the second radio button if there are multiple
            if not target_radio_name and len(radio_buttons) >= 2:
                # Often the second radio button is "In Numbers"
                rb = radio_buttons[1]  # Index 1 for second button
                target_radio_name = rb.get('name', '')
                target_radio_value = rb.get('value', '')
                self.logger.info(f"Using second radio button as fallback: name='{target_radio_name}', value='{target_radio_value}'")
            
            if not target_radio_name:
                self.logger.error("Could not find any suitable radio button for 'In Numbers'")
                return None
            
            # Set the radio button value
            form_fields[target_radio_name] = target_radio_value
            self.logger.info(f"Set radio button: {target_radio_name} = {target_radio_value}")
            
            # Set event target to trigger postback
            form_fields['__EVENTTARGET'] = target_radio_name
            form_fields['__EVENTARGUMENT'] = ''
            
            # Remove any conflicting form data from configuration
            config_keys_to_remove = ['form_data', 'radio_button_selection']
            for key in config_keys_to_remove:
                if key in form_fields:
                    del form_fields[key]
            
            # Remove any empty or None values
            form_fields = {k: v for k, v in form_fields.items() if v is not None and v != {}}
            
            # Log final form fields
            self.logger.info("Final form fields for submission:")
            for field, value in form_fields.items():
                if len(str(value)) > 100:
                    self.logger.info(f"  {field}: {str(value)[:100]}...")
                else:
                    self.logger.info(f"  {field}: {value}")
            
            # Submit the form
            return self._submit_form_and_get_response(url, form_fields)
            
        except Exception as e:
            self.logger.error(f"Error in Agewise form submission: {str(e)}")
            self.logger.error(traceback.format_exc())
            return None
    
    def _submit_form_and_get_response(self, url: str, form_fields: dict) -> Optional[BeautifulSoup]:
        """Submit form and return response"""
        try:
            self.logger.info(f"Submitting form to URL: {url}")
            
            headers = {
                'Content-Type': 'application/x-www-form-urlencoded',
                'Referer': url,
                'User-Agent': self.session.headers.get('User-Agent', ''),
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
            }
            
            # Make the POST request
            response = self.session.post(
                url,
                data=form_fields,
                headers=headers,
                verify=False,
                timeout=30
            )
            
            response.raise_for_status()
            self.logger.info(f"Form submission successful, status code: {response.status_code}")
            
            # Wait for processing
            time.sleep(3)
            
            # Parse the response
            result_soup = BeautifulSoup(response.text, 'html.parser')
            
            # Debug: Log table information
            tables = result_soup.find_all('table')
            self.logger.info(f"After form submission, found {len(tables)} tables")
            
            for i, table in enumerate(tables):
                rows = table.find_all('tr')
                cells_in_first_row = len(table.find_all('tr')[0].find_all(['td', 'th'])) if rows else 0
                self.logger.info(f"Table {i}: {len(rows)} rows, {cells_in_first_row} columns in first row")
                self.logger.info(f"Table {i} attributes: {table.attrs}")
            
            # Validate response
            self._validate_numbers_view(result_soup)
            
            return result_soup
            
        except requests.RequestException as e:
            self.logger.error(f"Request error during form submission: {str(e)}")
            return None
        except Exception as e:
            self.logger.error(f"Error submitting form: {str(e)}")
            return None

    def _extract_table_data(self, soup: BeautifulSoup, url: str) -> List[Dict[str, Any]]:
        """Enhanced table data extraction with better table detection for Agewise report"""
        try:
            # For Agewise report, we need to find the right table
            if self.report_name == 'Agewise Registered and Employed Persons':
                return self._extract_agewise_table_data(soup, url)
            
            # Original logic for other reports
            second_table_reports = [
                'average wage paid report',
                'mandays generated by pmay-g houses',
                'gp with no employment',
            ]
            
            use_second_table = self.report_name.lower() in second_table_reports
            
            # Special handling for mahila_mate report
            if self.report_name.lower() == 'mahila mate report':
                tables = soup.find_all('table', {'class': 'table table-bordered table-striped table-condensed table-hover'})
            else:
                tables = soup.find_all('table', self.table_identifier)
            
            if not tables:
                self.logger.error("Could not find data table")
                return []

            # Select appropriate table
            if use_second_table:
                if len(tables) < 2:
                    self.logger.error("Could not find second table for report that requires it")
                    return []
                table = tables[1]
            else:
                table = tables[0]

            return self._process_table_rows(table, url)

        except Exception as e:
            self.log_error(f"Error extracting table data from {url}", e)
            return []

    def _extract_agewise_table_data(self, soup: BeautifulSoup, url: str) -> List[Dict[str, Any]]:
        """Extract data specifically from Agewise report tables"""
        try:
            # Find all tables
            tables = soup.find_all('table')
            self.logger.info(f"Found {len(tables)} tables on page")
            
            # Look for the data table - it usually has specific characteristics
            data_table = None
            
            for i, table in enumerate(tables):
                rows = table.find_all('tr')
                if len(rows) < 2:  # Skip tables with no data rows
                    continue
                    
                # Check if this table has age-related data
                first_row_text = ' '.join([cell.get_text() for cell in rows[0].find_all(['td', 'th'])])
                second_row_text = ' '.join([cell.get_text() for cell in rows[1].find_all(['td', 'th']) if len(rows) > 1])
                
                # Look for indicators this is the age data table
                age_indicators = ['age', 'years', '18-30', '31-45', '46-58', 'above', 'total']
                has_age_data = any(indicator in (first_row_text + second_row_text).lower() 
                                for indicator in age_indicators)
                
                # Also check if it has the right number of columns (should be around 7 for age data)
                first_row_cells = rows[0].find_all(['td', 'th'])
                if has_age_data and len(first_row_cells) >= 6:
                    data_table = table
                    self.logger.info(f"Selected table {i} as data table (has age indicators and {len(first_row_cells)} columns)")
                    break
            
            # If no table found by content, try the largest table
            if not data_table:
                self.logger.warning("No table found by content analysis, using largest table")
                largest_table = None
                max_rows = 0
                
                for table in tables:
                    rows = table.find_all('tr')
                    if len(rows) > max_rows:
                        max_rows = len(rows)
                        largest_table = table
                
                data_table = largest_table
            
            if not data_table:
                self.logger.error("Could not find any suitable data table")
                return []
            
            return self._process_table_rows(data_table, url)
            
        except Exception as e:
            self.logger.error(f"Error extracting Agewise table data: {str(e)}")
            return []

    def _process_table_rows(self, table, url: str) -> List[Dict[str, Any]]:
        """Process table rows and extract data"""
        try:
            data = []
            rows = table.find_all('tr')[self.skip_rows:]
            
            self.logger.info(f"Processing {len(rows)} data rows")
            
            for row_idx, row in enumerate(rows):
                cells = row.find_all('td')
                
                if len(cells) < len(self.column_mappings):
                    self.logger.debug(f"Row {row_idx} has {len(cells)} cells, expected {len(self.column_mappings)}")
                    continue
                    
                # Skip total rows
                row_text = cells[0].text.strip().lower() if cells else ""
                if 'total' in row_text and row_text != 'total':
                    continue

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

                # Initialize row data based on level
                if self.level == 'DISTRICT':
                    row_data = {
                        'state_name': params.get('state_name', [''])[0],
                        'state_code': params.get('state_code', [''])[0],
                        'district_name': params.get('district_name', [''])[0],
                        'financial_year': financial_year
                    }
                elif self.level == 'BLOCK':
                    row_data = {
                        'state_name': params.get('state_name', [''])[0],
                        'state_code': params.get('state_code', [''])[0],
                        'district_name': params.get('district_name', [''])[0],
                        'district_code': params.get('district_code', [''])[0],
                        'block_name': params.get('block_name', [''])[0],
                        'financial_year': financial_year
                    }
                else:  # PANCHAYAT level
                    row_data = {
                        'state_name': params.get('state_name', [''])[0],
                        'state_code': params.get('state_code', [''])[0],
                        'district_name': params.get('district_name', [''])[0],
                        'district_code': params.get('district_code', [''])[0],
                        'block_name': params.get('block_name', [''])[0],
                        'block_code': params.get('block_code', [''])[0],
                        'financial_year': financial_year
                    }

                # Extract data from cells using column mappings
                for col_idx, cell in enumerate(cells):
                    str_idx = str(col_idx)
                    if str_idx in self.column_mappings:
                        col_config = self.column_mappings[str_idx]
                        col_name = col_config.get('name')
                        col_type = col_config.get('type', 'string')
                        
                        # Get cell value
                        value = cell.text.strip()
                        
                        # Convert based on type
                        if col_type == 'integer':
                            value = self.convert_to_int(value)
                        elif col_type == 'float':
                            value = self.convert_to_float(value)
                        
                        row_data[col_name] = value

                row_data['created_at'] = datetime.now()
                data.append(row_data)
                
                self.logger.debug(f"Processed row {row_idx}: {row_data}")

            self.logger.info(f"Successfully extracted {len(data)} rows of data")
            return data

        except Exception as e:
            self.logger.error(f"Error processing table rows: {str(e)}")
            return []

    def _validate_numbers_view(self, soup: BeautifulSoup) -> bool:
        """Validate that we're seeing numbers view"""
        try:
            # Look for tables with numeric data
            tables = soup.find_all('table')
            if not tables:
                return False
                
            # Check the content of tables
            numeric_patterns = 0
            percentage_patterns = 0
            
            for table in tables:
                table_text = table.get_text()
                # Count numeric values vs percentage values
                import re
                numbers = re.findall(r'\b\d+\b', table_text)
                percentages = re.findall(r'\d+%', table_text)
                
                numeric_patterns += len(numbers)
                percentage_patterns += len(percentages)
            
            self.logger.info(f"Found {numeric_patterns} numeric patterns and {percentage_patterns} percentage patterns")
            
            # If we have more numbers than percentages, we're likely in numbers view
            return numeric_patterns > percentage_patterns
            
        except Exception as e:
            self.logger.error(f"Error validating numbers view: {e}")
            return False

    def _validate_numbers_view(self, soup: BeautifulSoup) -> bool:
        """
        Validate that the page is showing numbers view (not percentage)
        """
        try:
            # Check for indicators that we're in numbers view
            page_text = soup.get_text().lower()
            
            # Count percentage symbols vs regular numbers
            percentage_count = page_text.count('%')
            
            # Look for table data
            tables = soup.find_all('table')
            if tables:
                table_text = ' '.join([table.get_text() for table in tables])
                
                # If we see a lot of percentage symbols, we might still be in percentage view
                if percentage_count > 5:  # Arbitrary threshold
                    self.logger.warning(f"Page contains {percentage_count} percentage symbols - may still be in percentage view")
                    return False
                else:
                    self.logger.info("Successfully switched to numbers view")
                    return True
            else:
                self.logger.warning("No tables found on the page after form submission")
                return False
                
        except Exception as e:
            self.logger.error(f"Error validating numbers view: {e}")
            return False

# def get_page_content(self, url: str, params=None) -> Optional[BeautifulSoup]:
#     """Enhanced get_page_content method with improved Agewise report handling"""
#     try:
#         self.logger.info(f"Fetching URL: {url}")
        
#         # Initial GET request
#         response = self.session.get(url, params=params, verify=False)
#         response.raise_for_status()
#         initial_soup = BeautifulSoup(response.text, 'html.parser')
        
#         # Check if this is the Agewise report that needs special handling
#         if self.report_name == 'Agewise Registered and Employed Persons':
#             self.logger.info("Processing Agewise Registered and Employed Persons report with enhanced handler")
#             return self._handle_agewise_form_submission(url, initial_soup)
        
#         # Check if form submission is needed based on html_parser configuration
#         needs_form_submit = (
#             self.scraper_config.get('form_config') and 
#             self.scraper_config.get('requires_form_submit')
#         )
        
#         if needs_form_submit:
#             self.logger.info(f"Form submission needed for report: {self.report_name}")
#             # Use the original form submission logic for other reports
#             form_data = self.scraper_config['form_config'].get('form_data', {}).copy()
            
#             # Get the required hidden fields
#             for field in ['__VIEWSTATE', '__VIEWSTATEGENERATOR', '__EVENTVALIDATION']:
#                 field_element = initial_soup.find('input', {'name': field})
#                 if field_element:
#                     form_data[field] = field_element.get('value', '')
            
#             # Make POST request
#             response = self.session.post(
#                 url,
#                 data=form_data,
#                 headers={'Content-Type': 'application/x-www-form-urlencoded'}
#             )
#             return BeautifulSoup(response.content, 'html.parser')
#         else:
#             # If no form submission needed, return initial soup
#             return initial_soup
        
#     except Exception as e:
#         self.logger.error(f"Error fetching page {url}: {str(e)}")
#         self.logger.error(traceback.format_exc())
#         return None
    # def _handle_form_submission(self, url: str, soup: BeautifulSoup) -> Optional[BeautifulSoup]:
    #     """Handle form submission if present"""
    #     try:
    #         form = soup.find('form', {'id': 'form1'})
    #         if not form:
    #             self.logger.warning("No form found on page")
    #             return soup

    #         # Get form fields
    #         form_fields = {}
            
    #         # Get all input fields (hidden and visible)
    #         for input_tag in form.find_all('input'):
    #             if 'name' in input_tag.attrs:
    #                 form_fields[input_tag['name']] = input_tag.get('value', '')

    #         # Add any specific form configuration from scraper_config
    #         if self.form_config:
    #             form_fields.update(self.form_config)
    #         if self.report_name.lower() == 'Agewise Registered and Employed Persons':
    #             form_fields['rblView'] = 'ContentPlaceHolder1_RadioButtonList1_1'

    #         # Log form submission details
    #         self.logger.info(f"Submitting form to URL: {url}")
    #         self.logger.debug(f"Form fields: {form_fields}")

    #         # Submit form
    #         response = self.session.post(
    #             url,
    #             data=form_fields,
    #             headers={'Referer': url},
    #             verify=False
    #         )
    #         response.raise_for_status()
            
    #         return BeautifulSoup(response.text, 'html.parser')

    #     except Exception as e:
    #         self.log_error(f"Error in form submission for {url}", e)
    #         return None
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
    
    # def save_data(self, data: List[Dict[str, Any]]) -> bool:
    #     """
    #     Save scraped data to database using PostgreSQL's UPSERT functionality.
    #     """
    #     try:
    #         if not data:
    #             self.logger.warning("No data to save")
    #             return False

    #         # Determine the key columns based on level
    #         if self.level == 'DISTRICT':
    #             key_columns = ['state_code', 'district_name', 'financial_year']
    #         elif self.level == 'BLOCK':
    #             key_columns = ['state_code', 'district_code', 'block_name', 'financial_year']
    #         else:  # PANCHAYAT level
    #             key_columns = ['state_code', 'district_code', 'block_code', 'panchayat_name', 'financial_year']
            
    #         # Filter out key columns that aren't in the data
    #         key_columns = [col for col in key_columns if col in data[0]]
            
    #         if not key_columns:
    #             self.logger.error("No valid key columns found for upsert operation")
    #             return False
                    
    #         # Get all columns from the data
    #         columns = list(data[0].keys())
            
    #         # Create the SQL for the column list
    #         column_list = ', '.join(f'"{col}"' for col in columns)
            
    #         # Create the update part (what to update when there's a conflict)
    #         update_columns = [col for col in columns if col not in key_columns]
    #         update_list = ', '.join(f'"{col}" = EXCLUDED."{col}"' for col in update_columns)
            
    #         # Construct the base query without the VALUES part
    #         query = f"""
    #             INSERT INTO {self.table_name} ({column_list})
    #             VALUES %s
    #             ON CONFLICT ({', '.join(f'"{col}"' for col in key_columns)})
    #             DO UPDATE SET {update_list}
    #         """
    #         print(query)
            
    #         # Prepare values for all records
    #         batch_values = [
    #             [row.get(col) for col in columns]
    #             for row in data
    #         ]
            
    #         # Execute batch upsert using execute_values
    #         with self.db.get_cursor() as cursor:
    #             from psycopg2.extras import execute_values
    #             execute_values(cursor, query, batch_values)
                
    #         self.logger.info(f"Successfully upserted {len(data)} records into {self.table_name}")
    #         return True

    #     except Exception as e:
    #         self.logger.error(f"Error upserting data: {str(e)}")
    #         self.logger.error(traceback.format_exc())
    #         return False

    def _process_block(self, block: Dict[str, str], district_name: str) -> List[Dict[str, Any]]:
        """Process a block for panchayat level data"""
        try:
            # Get initial block page
            self.logger.info(f"Processing block: {block['name']}")
            initial_soup = self.get_page_content(block['url'])
            if not initial_soup:
                return []

            # If form submission is needed
            if self.needs_form:
                self.logger.info(f"Submitting form for block {block['name']}")
                soup = self._handle_form_submission(block['url'], initial_soup)
                if not soup:
                    return []
            else:
                # Use the initial page content directly
                soup = initial_soup

            # Extract data from the page
            return self._extract_table_data(soup, block['url'])

        except Exception as e:
            self.logger.error(f"Error processing block {block['name']}: {e}")
            self.logger.error(traceback.format_exc())
            return []

    def _extract_district_links(self, soup: BeautifulSoup) -> List[Dict[str, str]]:
        """Extract district links from state page"""
        district_links = []
        try:
            links = soup.find_all('a', href=re.compile(r'district_code='))
            for link in links:
                district_links.append({
                    'name': self.clean_text(link.text),
                    'url': self.get_absolute_url(link['href'])
                })
        except Exception as e:
            self.logger.error(f"Error extracting district links: {e}")
        return district_links

    def _extract_block_links(self, soup: BeautifulSoup) -> List[Dict[str, str]]:
        """Extract block links from district page"""
        block_links = []
        try:
            links = soup.find_all('a', href=re.compile(r'block_code='))
            for link in links:
                block_links.append({
                    'name': self.clean_text(link.text),
                    'url': self.get_absolute_url(link['href'])
                })
        except Exception as e:
            self.logger.error(f"Error extracting block links: {e}")
        return block_links

    def convert_to_int(self, value: str) -> int:
        """Convert string to integer, handling empty strings and non-numeric values"""
        try:
            # Remove any non-numeric characters (except minus sign)
            cleaned_value = ''.join(c for c in value if c.isdigit() or c == '-')
            return int(cleaned_value) if cleaned_value else 0
        except (ValueError, TypeError):
            return 0

    def convert_to_float(self, value: str) -> float:
        """Convert string to float, handling special cases"""
        try:
            # Remove any commas and whitespace
            cleaned = str(value).strip().replace(',', '')
            if not cleaned or cleaned == '-':
                return 0.0
            return float(cleaned)
        except (ValueError, TypeError):
            return 0.0

    def clean_text(self, text: str) -> str:
        """Clean text data"""
        if not text:
            return ""
        return " ".join(str(text).strip().split())

    def _get_panchayat_report_url(self, block_url: str) -> str:
        """Convert block URL to panchayat report URL"""
        try:
            # Extract parameters from block URL
            parsed = urlparse(block_url)
            params = parse_qs(parsed.query)
            
            # Construct panchayat report URL
            new_params = {
                'state_name': params.get('state_name', [''])[0],
                'state_code': params.get('state_code', [''])[0],
                'district_code': params.get('district_code', [''])[0],
                'block_code': params.get('block_code', [''])[0],
                'fin_year': params.get('fin_year', [''])[0],
                'page': 'p',  # Change to panchayat page
                'lflag': 'eng'
            }
            
            # Construct the new URL
            base_url = "https://nreganarep.nic.in/netnrega/app_issue.aspx"
            return f"{base_url}?{urlencode(new_params)}"

        except Exception as e:
            self.logger.error(f"Error constructing panchayat URL: {e}")
            return ""

    def _process_panchayat_level_data(self, block: Dict[str, str], district: Dict[str, str]) -> List[Dict[str, Any]]:
        """Process panchayat level data with form submission"""
        try:
            # Get initial block page
            self.logger.info(f"Fetching initial page for block: {block['name']}")
            initial_response = self.session.get(block['url'], verify=False)
            initial_response.raise_for_status()
            soup = BeautifulSoup(initial_response.text, 'html.parser')

            # Debug information
            self.logger.info(f"Initial URL: {block['url']}")
            
            # Find form and get necessary form data
            form = soup.find('form', {'id': 'form1'})
            if not form:
                self.logger.error("Could not find form with id 'form1'")
                return []

            # Extract form fields
            form_fields = self._extract_form_fields(soup)
            if not form_fields:
                self.logger.error("Failed to extract form fields")
                return []

            # Debug form fields
            self.logger.info("Found form fields:")
            for field, value in form_fields.items():
                self.logger.info(f"- {field}: {value[:50]}...")  # Log first 50 chars of each field

            # Prepare form data
            form_data = {
                **form_fields,
                '__EVENTTARGET': '',
                '__EVENTARGUMENT': '',
                'ctl00$ContentPlaceHolder1$ddl_state': block.get('state_code', '17'),
                'ctl00$ContentPlaceHolder1$ddl_district': block.get('district_code', ''),
                'ctl00$ContentPlaceHolder1$ddl_block': block.get('block_code', ''),
                'ctl00$ContentPlaceHolder1$btn_submit': 'Submit'
            }

            # Submit form
            self.logger.info(f"Submitting form for block: {block['name']}")
            headers = {
                'Content-Type': 'application/x-www-form-urlencoded',
                'Referer': block['url']
            }
            response = self.session.post(block['url'], data=form_data, headers=headers, verify=False)
            response.raise_for_status()

            # Debug response
            self.logger.info(f"Form submission status code: {response.status_code}")
            
            # Process response
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # Debug table search
            tables = soup.find_all('table')
            self.logger.info(f"Found {len(tables)} tables on the page")
            
            # Get table identifier from config
            table_identifier = self.table_identifier
            self.logger.info(f"Looking for table with attributes: {table_identifier}")

            # Try to find the specific table
            target_table = soup.find('table', table_identifier)
            if target_table:
                self.logger.info("Found target table!")
                return self._extract_panchayat_data(soup, block, district)
            else:
                self.logger.error("Target table not found. Available tables:")
                for idx, table in enumerate(tables):
                    self.logger.error(f"Table {idx} attributes: {table.attrs}")
                return []

        except Exception as e:
            self.logger.error(f"Error processing panchayat data for block {block['name']}: {e}")
            self.logger.error(traceback.format_exc())
            return []

    def _extract_form_fields(self, soup: BeautifulSoup) -> Dict[str, str]:
        """Extract all necessary form fields"""
        try:
            form_fields = {}
            
            # Find all hidden input fields
            hidden_inputs = soup.find_all('input', type='hidden')
            for hidden in hidden_inputs:
                if 'name' in hidden.attrs and 'value' in hidden.attrs:
                    form_fields[hidden['name']] = hidden['value']

            # Specifically check for crucial ASP.NET fields
            crucial_fields = ['__VIEWSTATE', '__EVENTVALIDATION', '__VIEWSTATEGENERATOR']
            for field in crucial_fields:
                if field not in form_fields:
                    element = soup.find('input', {'name': field})
                    if element and 'value' in element.attrs:
                        form_fields[field] = element['value']
                    else:
                        self.logger.warning(f"Missing crucial form field: {field}")

            return form_fields
        except Exception as e:
            self.logger.error(f"Error extracting form fields: {e}")
            self.logger.error(traceback.format_exc())
            return {}

    def _get_table_info(self, soup: BeautifulSoup) -> None:
        """Debug helper to get information about tables on the page"""
        tables = soup.find_all('table')
        self.logger.info(f"Found {len(tables)} tables on page")
        for idx, table in enumerate(tables):
            self.logger.info(f"Table {idx} attributes: {table.attrs}")
            rows = table.find_all('tr')
            self.logger.info(f"Table {idx} has {len(rows)} rows")
            if rows:
                first_row_cells = rows[0].find_all(['td', 'th'])
                self.logger.info(f"First row has {len(first_row_cells)} cells")

    def create_table_from_schema(self) -> bool:
        """Create table using schema from configuration"""
        try:
            if not self.schema:
                self.logger.error("No schema defined in configuration")
                return False

            # Execute the schema SQL to create table
            self.db.execute_query(self.schema)
            self.logger.info(f"Successfully created table {self.table_name}")
            return True

        except Exception as e:
            self.logger.error(f"Error creating table: {str(e)}")
            return False

def process_report(report: Dict[str, Any]) -> bool:
    """Process a single report"""
    db = None
    try:
        db = Database()
        report_id = report['id']
        
        # Prepare report config
        report_config = {
            'id': report['id'],
            'Report_name': report['Report_name'],  # Changed from 'name'
            'Report_url': report['Report_url'],    # Changed from 'url'
            'Level': report['Level'],              # Changed from 'level'
            'table_name': report['table_name'],
            'Schema': report['Schema'],            # Changed from 'schema'
            'scraper_config': report['html_parser'],
            'needs_form': report.get('needs_form', False)
        }

        # Initialize scraper
        scraper = NREGAScraper(report_config)

        # Scrape data
        success = scraper.scrape_data()

        return success

    except Exception as e:
        logger.error(f"Error processing report {report_id}: {e}")
        return False