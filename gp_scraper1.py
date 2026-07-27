import logging
from typing import Dict, Any, List, Optional, Union
from bs4 import BeautifulSoup
import re
import traceback
import time
import json
import os
import csv
from urllib.parse import parse_qs, urlparse, urlencode, urljoin
from datetime import datetime
from dataclasses import dataclass, field, asdict
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.common.exceptions import TimeoutException, NoSuchElementException, ElementClickInterceptedException
from database import Database
from config import SCRAPER_CONFIG, SCRAPER_STATUS, get_financial_year

logger = logging.getLogger(__name__)


# ============================================================================
# SCHEMA CHANGE DETECTION CLASSES
# ============================================================================

@dataclass
class ColumnMapping:
    """Represents a single column mapping"""
    db_column: str
    scraped_column: str
    column_index: int
    column_type: str = 'TEXT'
    is_active: bool = True
    date_added: str = ''
    date_removed: Optional[str] = None
    date_change_recorded: str = ''
    
    def to_dict(self) -> Dict:
        return asdict(self)


@dataclass
class SchemaChange:
    """Represents a detected schema change"""
    change_type: str  # 'added' or 'removed'
    scraped_column: str
    db_column: str
    column_index: Optional[int]
    detected_at: str
    column_type: str = 'TEXT'


@dataclass
class SchemaChangeResult:
    """Container for schema change detection results"""
    added: List[SchemaChange] = field(default_factory=list)
    removed: List[SchemaChange] = field(default_factory=list)
    
    def has_changes(self) -> bool:
        return len(self.added) > 0 or len(self.removed) > 0
    
    def to_dict(self) -> Dict:
        return {
            'added': [asdict(c) for c in self.added],
            'removed': [asdict(c) for c in self.removed],
            'has_changes': self.has_changes(),
            'total_added': len(self.added),
            'total_removed': len(self.removed)
        }


class SchemaChangeDetector:
    """Detects schema changes in MNREGA report tables"""
    
    def __init__(self, report_id: int, table_name: str, mapping_file_path: Optional[str] = None):
        self.report_id = report_id
        self.table_name = table_name
        self.mapping_file_path = mapping_file_path or f'./mappings/{table_name}_column_mapping.csv'
        self.column_mappings: Dict[str, ColumnMapping] = {}
        self.detected_headers: List[Dict] = []
        self._load_mappings()
    
    def _load_mappings(self) -> None:
        """Load existing column mappings from CSV file"""
        if os.path.exists(self.mapping_file_path):
            try:
                with open(self.mapping_file_path, 'r', encoding='utf-8') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        mapping = ColumnMapping(
                            db_column=row['db_column'],
                            scraped_column=row['scraped_column'],
                            column_index=int(row.get('column_index', 0)),
                            column_type=row.get('column_type', 'TEXT'),
                            is_active=row.get('is_active', 'True').lower() == 'true',
                            date_added=row.get('date_added', ''),
                            date_removed=row.get('date_removed') or None,
                            date_change_recorded=row.get('date_change_recorded', '')
                        )
                        self.column_mappings[mapping.scraped_column] = mapping
                logger.info(f"Loaded {len(self.column_mappings)} column mappings from {self.mapping_file_path}")
            except Exception as e:
                logger.error(f"Error loading mappings from CSV: {e}")
        else:
            logger.info(f"No existing mapping file found at {self.mapping_file_path}")
    
    @staticmethod
    def sanitize_column_value(value: str) -> str:
        """Clean and normalize header text"""
        if not value:
            return ""
        value = re.sub(r'<[^>]+>', '', str(value))
        value = value.replace('\n', ' ').replace('\r', ' ').replace('\t', ' ')
        value = re.sub(r'[^\x20-\x7E]', ' ', value)
        value = re.sub(r'\s+', ' ', value).strip()
        return value
    
    @staticmethod
    def generate_db_column_name(header: str, index: int = 0) -> str:
        """Generate a valid database column name from header text"""
        if not header:
            return f"column_{index}"
        name = re.sub(r'[^a-zA-Z0-9\s]', '', header)
        name = re.sub(r'\s+', ' ', name).strip()
        name = name.lower().replace(' ', '_')
        name = re.sub(r'_+', '_', name)
        if name and name[0].isdigit():
            name = 'col_' + name
        if len(name) > 60:
            name = name[:60]
        return name or f"column_{index}"
    
    def extract_headers_from_html(self, html_content: str, table_index: int = 1, 
                                   header_row_count: int = 1, skip_rows: int = 0,
                                   table_identifier: Optional[Dict] = None) -> List[Dict]:
        """Extract column headers from HTML table"""
        soup = BeautifulSoup(html_content, 'html.parser')
        
        if table_identifier:
            tables = soup.find_all('table', table_identifier)
        else:
            tables = soup.find_all('table')
        
        if len(tables) <= table_index:
            logger.error(f"Table index {table_index} not found. Found {len(tables)} tables.")
            return []
        
        table = tables[table_index]
        rows = table.find_all('tr')
        
        if len(rows) <= skip_rows:
            logger.error(f"Not enough rows. Found {len(rows)}, skip_rows={skip_rows}")
            return []
        
        headers = []
        header_rows = rows[skip_rows:skip_rows + header_row_count]
        
        if header_row_count == 1:
            header_row = header_rows[0]
            cells = header_row.find_all(['th', 'td'])
            for idx, cell in enumerate(cells):
                header_text = self.sanitize_column_value(cell.get_text())
                headers.append({
                    'index': idx,
                    'scraped_column': header_text,
                    'db_column': self.generate_db_column_name(header_text, idx),
                    'colspan': int(cell.get('colspan', 1) or 1),
                    'rowspan': int(cell.get('rowspan', 1) or 1)
                })
        else:
            headers = self._parse_multi_row_headers(header_rows)
        
        self.detected_headers = headers
        logger.info(f"Extracted {len(headers)} headers from table")
        return headers
    
    def _parse_multi_row_headers(self, header_rows) -> List[Dict]:
        """Parse multi-row headers with colspan/rowspan support"""
        if not header_rows:
            return []
        
        main_headers = []
        first_row = header_rows[0]
        cells = first_row.find_all(['th', 'td'])
        
        for cell in cells:
            text = self.sanitize_column_value(cell.get_text())
            colspan = int(cell.get('colspan', 1) or 1)
            rowspan = int(cell.get('rowspan', 1) or 1)
            for _ in range(colspan):
                main_headers.append({'text': text, 'colspan': colspan, 'rowspan': rowspan})
        
        if len(header_rows) == 1:
            return [
                {
                    'index': idx,
                    'scraped_column': h['text'],
                    'db_column': self.generate_db_column_name(h['text'], idx),
                    'colspan': h['colspan'],
                    'rowspan': h['rowspan']
                }
                for idx, h in enumerate(main_headers)
            ]
        
        sub_headers = []
        second_row = header_rows[1]
        sub_cells = second_row.find_all(['th', 'td'])
        sub_cell_idx = 0
        
        for main_h in main_headers:
            if main_h['colspan'] > 1 and main_h['rowspan'] == 1:
                if sub_cell_idx < len(sub_cells):
                    sub_text = self.sanitize_column_value(sub_cells[sub_cell_idx].get_text())
                    full_header = f"{main_h['text']} - {sub_text}" if sub_text else main_h['text']
                    sub_headers.append({'main': main_h['text'], 'sub': sub_text, 'full': full_header})
                    sub_cell_idx += 1
                else:
                    sub_headers.append({'main': main_h['text'], 'sub': '', 'full': main_h['text']})
            else:
                sub_headers.append({'main': main_h['text'], 'sub': '', 'full': main_h['text']})
        
        return [
            {
                'index': idx,
                'scraped_column': h['full'],
                'db_column': self.generate_db_column_name(h['full'], idx),
                'main_header': h['main'],
                'sub_header': h['sub']
            }
            for idx, h in enumerate(sub_headers)
        ]
    
    def detect_schema_changes(self, detected_headers: Optional[List[Dict]] = None) -> SchemaChangeResult:
        """Detect schema changes by comparing detected headers with existing mappings"""
        if detected_headers is None:
            detected_headers = self.detected_headers
        
        if not detected_headers:
            logger.warning("No headers to compare")
            return SchemaChangeResult()
        
        result = SchemaChangeResult()
        current_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        
        active_mappings = {k: v for k, v in self.column_mappings.items() if v.is_active}
        detected_names = {h['scraped_column'] for h in detected_headers}
        
        # Check for ADDED columns
        for header in detected_headers:
            scraped_col = header['scraped_column']
            if scraped_col not in active_mappings:
                result.added.append(SchemaChange(
                    change_type='added',
                    scraped_column=scraped_col,
                    db_column=header['db_column'],
                    column_index=header['index'],
                    detected_at=current_time,
                    column_type=self._infer_column_type(scraped_col)
                ))
        
        # Check for REMOVED columns
        for scraped_col, mapping in active_mappings.items():
            if scraped_col not in detected_names:
                result.removed.append(SchemaChange(
                    change_type='removed',
                    scraped_column=scraped_col,
                    db_column=mapping.db_column,
                    column_index=mapping.column_index,
                    detected_at=current_time,
                    column_type=mapping.column_type
                ))
        
        if result.has_changes():
            logger.warning(f"Schema changes detected! Added: {len(result.added)}, Removed: {len(result.removed)}")
        else:
            logger.info("No schema changes detected")
        
        return result
    
    def _infer_column_type(self, header: str) -> str:
        """Infer SQL column type from header name"""
        header_lower = header.lower()
        if any(word in header_lower for word in ['amount', 'expenditure', 'wage', 'payment', 'cost']):
            return 'DECIMAL(15,2)'
        if any(word in header_lower for word in ['date', 'dt']):
            return 'DATE'
        if any(word in header_lower for word in ['count', 'number', 'no.', 'no of', 'total', 'qty']):
            return 'INT'
        if any(word in header_lower for word in ['percentage', 'percent', '%']):
            return 'DECIMAL(5,2)'
        return 'VARCHAR(255)'
    
    def apply_schema_changes(self, changes: SchemaChangeResult) -> None:
        """Apply detected schema changes to the mappings"""
        current_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        
        for change in changes.added:
            new_mapping = ColumnMapping(
                db_column=change.db_column,
                scraped_column=change.scraped_column,
                column_index=change.column_index or 0,
                column_type=change.column_type,
                is_active=True,
                date_added=current_time,
                date_removed=None,
                date_change_recorded=current_time
            )
            self.column_mappings[change.scraped_column] = new_mapping
            logger.info(f"Added new mapping: {change.scraped_column} -> {change.db_column}")
        
        for change in changes.removed:
            if change.scraped_column in self.column_mappings:
                self.column_mappings[change.scraped_column].is_active = False
                self.column_mappings[change.scraped_column].date_removed = current_time
                self.column_mappings[change.scraped_column].date_change_recorded = current_time
                logger.info(f"Deactivated mapping: {change.scraped_column}")
    
    def initialize_mappings_from_headers(self, headers: List[Dict]) -> None:
        """Initialize mappings from detected headers (for first run)"""
        current_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        for header in headers:
            if header['scraped_column'] not in self.column_mappings:
                self.column_mappings[header['scraped_column']] = ColumnMapping(
                    db_column=header['db_column'],
                    scraped_column=header['scraped_column'],
                    column_index=header['index'],
                    column_type=self._infer_column_type(header['scraped_column']),
                    is_active=True,
                    date_added=current_time,
                    date_change_recorded=current_time
                )
    
    def save_mapping_file(self) -> bool:
        """Save column mappings to CSV file"""
        try:
            os.makedirs(os.path.dirname(self.mapping_file_path) or '.', exist_ok=True)
            fieldnames = ['db_column', 'scraped_column', 'column_index', 'column_type',
                          'is_active', 'date_added', 'date_removed', 'date_change_recorded']
            
            with open(self.mapping_file_path, 'w', encoding='utf-8', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                for mapping in self.column_mappings.values():
                    writer.writerow(mapping.to_dict())
            
            logger.info(f"Saved {len(self.column_mappings)} mappings to {self.mapping_file_path}")
            return True
        except Exception as e:
            logger.error(f"Error saving mapping file: {e}")
            return False
    
    def generate_schema_change_report(self, changes: SchemaChangeResult) -> str:
        """Generate human-readable schema change report"""
        lines = [
            "=" * 60,
            "SCHEMA CHANGE REPORT",
            f"Report ID: {self.report_id}",
            f"Table: {self.table_name}",
            f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            "=" * 60, ""
        ]
        
        if not changes.has_changes():
            lines.append("✅ No schema changes detected.")
        else:
            if changes.added:
                lines.append(f"➕ ADDED COLUMNS ({len(changes.added)}):")
                lines.append("-" * 40)
                for c in changes.added:
                    lines.append(f"  • {c.scraped_column}")
                    lines.append(f"    DB Column: {c.db_column}")
                    lines.append(f"    Type: {c.column_type}")
                    lines.append(f"    Index: {c.column_index}")
                lines.append("")
            
            if changes.removed:
                lines.append(f"➖ REMOVED COLUMNS ({len(changes.removed)}):")
                lines.append("-" * 40)
                for c in changes.removed:
                    lines.append(f"  • {c.scraped_column}")
                    lines.append(f"    DB Column: {c.db_column}")
                lines.append("")
        
        lines.append("=" * 60)
        return "\n".join(lines)
    
    def get_mapping_summary(self) -> Dict:
        """Get summary of current mappings"""
        active = sum(1 for m in self.column_mappings.values() if m.is_active)
        return {
            'report_id': self.report_id,
            'table_name': self.table_name,
            'total_mappings': len(self.column_mappings),
            'active_mappings': active,
            'inactive_mappings': len(self.column_mappings) - active,
            'mapping_file': self.mapping_file_path
        }


# ============================================================================
# MAIN SCRAPER CLASS
# ============================================================================

class GPWithNoEmploymentSeleniumScraper:
    """Selenium-based scraper for GP with No Employment report with month dropdown handling"""
    
    def __init__(self, report_config: Dict[str, Any]):
        self.report_id = report_config['id']
        self.report_name = report_config['Report_name']
        self.url = report_config['Report_url']
        self.level = report_config.get('Level', 'BLOCK').upper()
        self.table_name = report_config['table_name']
        self.schema = report_config['Schema']
        
        # Extract financial year from URL
        parsed_url = urlparse(self.url)
        query_params = parse_qs(parsed_url.query)
        self.financial_year = query_params.get('fin_year', [''])[0]
        
        # If no financial year in URL, use the current financial year
        if not self.financial_year:
            self.financial_year = get_financial_year()
            self._update_url_with_financial_year()
        
        logger.info(f"Using financial year: {self.financial_year}")
        
        # Parse scraper config JSON
        config_json = report_config.get('scraper_config') or report_config.get('html_parser')
        if isinstance(config_json, str):
            self.scraper_config = json.loads(config_json)
        else:
            self.scraper_config = config_json or {}
            
        # Extract specific configurations
        self.column_mappings = self.scraper_config.get('column_mappings', {})
        self.table_identifier = self.scraper_config.get('table_identifier', {})
        self.skip_rows = self.scraper_config.get('skip_rows', 1)
        
        # Initialize database connection
        self.db = Database()
        
        # Selenium driver (will be initialized when needed)
        self.driver = None
        self.wait = None
        
        # === SCHEMA DETECTION: Initialize schema change detector ===
        self.schema_detector = SchemaChangeDetector(
            report_id=self.report_id,
            table_name=self.table_name,
            mapping_file_path=f'./mappings/{self.table_name}_column_mapping.csv'
        )
        self._schema_checked = False
        self._schema_changes: Optional[SchemaChangeResult] = None
        
        logger.info(f"Initialized GP With No Employment Selenium scraper for report {self.report_id}")
    
    def _update_url_with_financial_year(self) -> None:
        """Update the URL with the current financial year"""
        parsed_url = urlparse(self.url)
        base_url = parsed_url.scheme + "://" + parsed_url.netloc + parsed_url.path
        
        # Preserve all existing query parameters
        query_params = parse_qs(parsed_url.query)
        query_params['fin_year'] = [self.financial_year]
        query_params = {k: v for k, v in query_params.items() if v and v[0]}
        
        self.url = base_url + '?' + urlencode(query_params, doseq=True)
        logger.info(f"Updated URL with financial year {self.financial_year}: {self.url}")

    def _setup_driver(self) -> bool:
        """Initialize Chrome WebDriver with appropriate options"""
        try:
            chrome_options = Options()
            chrome_options.add_argument('--headless')  # Run in background
            chrome_options.add_argument('--no-sandbox')
            chrome_options.add_argument('--disable-dev-shm-usage')
            chrome_options.add_argument('--disable-gpu')
            chrome_options.add_argument('--window-size=1920,1080')
            chrome_options.add_argument('--disable-extensions')
            chrome_options.add_argument('--disable-logging')
            chrome_options.add_argument('--disable-web-security')
            chrome_options.add_argument('--allow-running-insecure-content')
            chrome_options.add_argument('--ignore-certificate-errors')
            chrome_options.add_argument('--ignore-ssl-errors')
            
            # Set user agent
            chrome_options.add_argument(f'--user-agent={SCRAPER_CONFIG["USER_AGENT"]}')
            
            # Initialize the driver
            self.driver = webdriver.Chrome(options=chrome_options)
            self.driver.implicitly_wait(10)
            self.wait = WebDriverWait(self.driver, 20)
            
            logger.info("Chrome WebDriver initialized successfully")
            return True
            
        except Exception as e:
            logger.error(f"Failed to initialize WebDriver: {e}")
            return False

    def _cleanup_driver(self) -> None:
        """Clean up the WebDriver"""
        if self.driver:
            try:
                self.driver.quit()
                logger.info("WebDriver cleaned up successfully")
            except Exception as e:
                logger.error(f"Error cleaning up WebDriver: {e}")

    # === SCHEMA DETECTION: Method to check and detect schema changes ===
    def check_and_detect_schema_changes(self, html_content: str) -> SchemaChangeResult:
        """
        Check for schema changes in the scraped HTML.
        Call this once when you first load a page with data.
        
        Args:
            html_content: HTML content from the page
            
        Returns:
            SchemaChangeResult with detected changes
        """
        logger.info("=" * 50)
        logger.info("CHECKING FOR SCHEMA CHANGES...")
        logger.info("=" * 50)
        
        # Extract headers from HTML
        headers = self.schema_detector.extract_headers_from_html(
            html_content=html_content,
            table_index=1,  # Second table (index 1)
            header_row_count=1,  # Number of header rows
            skip_rows=0,
            table_identifier=self.table_identifier
        )
        
        if not headers:
            logger.warning("Could not extract headers from HTML")
            return SchemaChangeResult()
        
        # Log extracted headers
        logger.info(f"Extracted {len(headers)} headers:")
        for h in headers:
            logger.info(f"  [{h['index']}] {h['scraped_column']} -> {h['db_column']}")
        
        # Detect changes by comparing with existing mappings
        changes = self.schema_detector.detect_schema_changes(headers)
        
        if changes.has_changes():
            logger.warning(f"⚠️ SCHEMA CHANGES DETECTED!")
            logger.warning(f"   Added columns: {len(changes.added)}")
            logger.warning(f"   Removed columns: {len(changes.removed)}")
            
            # Apply changes to mappings
            self.schema_detector.apply_schema_changes(changes)
            
            # Save updated mappings to CSV
            self.schema_detector.save_mapping_file()
            
            # Generate and log report
            report = self.schema_detector.generate_schema_change_report(changes)
            logger.info(f"\n{report}")
            
            # Save report to file
            self._save_schema_change_report(changes)
        else:
            logger.info("✅ No schema changes detected - table structure is unchanged")
            
            # Create initial mapping file if it doesn't exist
            if not os.path.exists(self.schema_detector.mapping_file_path):
                self.schema_detector.initialize_mappings_from_headers(headers)
                self.schema_detector.save_mapping_file()
                logger.info(f"Created initial mapping file: {self.schema_detector.mapping_file_path}")
        
        self._schema_checked = True
        self._schema_changes = changes
        
        logger.info("=" * 50)
        return changes
    
    def _save_schema_change_report(self, changes: SchemaChangeResult) -> None:
        """Save schema change report to file"""
        try:
            os.makedirs('./schema_reports', exist_ok=True)
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            filename = f'./schema_reports/{self.table_name}_changes_{timestamp}.txt'
            
            report = self.schema_detector.generate_schema_change_report(changes)
            
            with open(filename, 'w', encoding='utf-8') as f:
                f.write(report)
            
            logger.info(f"Schema change report saved to: {filename}")
        except Exception as e:
            logger.error(f"Error saving schema change report: {e}")
    
    # === SCHEMA DETECTION: Public API methods ===
    def get_schema_changes(self) -> Optional[SchemaChangeResult]:
        """Get the schema changes detected in this session"""
        return self._schema_changes
    
    def get_column_mapping_summary(self) -> Dict:
        """Get summary of current column mappings"""
        return self.schema_detector.get_mapping_summary()

    def scrape_data(self) -> bool:
        """Main method to scrape data for all months using Selenium"""
        try:
            # Setup WebDriver
            if not self._setup_driver():
                logger.error("Failed to setup WebDriver")
                return False
            
            # Create or verify table exists
            if not self.create_table_from_schema():
                logger.error("Failed to create or verify table schema")
                return False
            
            # Update report status to in progress
            self.update_report_status(SCRAPER_STATUS['IN_PROGRESS'])
            
            total_records = 0
            
            try:
                # Navigate to the initial page
                logger.info(f"Navigating to URL: {self.url}")
                self.driver.get(self.url)
                time.sleep(3)  # Wait for page to load
                
                # === SCHEMA DETECTION: Check for schema changes on first page load ===
                if not self._schema_checked:
                    page_source = self.driver.page_source
                    schema_changes = self.check_and_detect_schema_changes(page_source)
                    
                    # Log summary
                    summary = self.get_column_mapping_summary()
                    logger.info(f"Column mapping summary: {summary['active_mappings']} active, {summary['inactive_mappings']} inactive")
                
                logger.info(f"Scraping page as-is (no month selection) for financial year: {self.financial_year}")
                
                # Select "All Districts" radio button
                if not self._select_all_districts_radio():
                    logger.error("Failed to select 'All Districts' radio button")
                    self.update_report_status(SCRAPER_STATUS['FAILED'], "Failed to select 'All Districts' radio button")
                    return False
                
                time.sleep(3)
                
                if self.level == 'DISTRICT':
                    # For district level, extract data directly from current page
                    data = self._extract_table_data_selenium()
                    
                    # Add financial year info to each record
                    for record in data:
                        record['financial_year'] = self.financial_year
                    
                    # Save the data
                    if data:
                        self.save_data(data)
                        total_records += len(data)
                        
                elif self.level == 'BLOCK':
                    # For block level, get district links and process each
                    district_links = self._get_district_links()
                    logger.info(f"Found {len(district_links)} districts")
                    
                    if len(district_links) < 50:
                        logger.warning(f"Expected around 52 districts but only found {len(district_links)}")
                    
                    # Process each district
                    for i, district in enumerate(district_links):
                        try:
                            # Navigate to district page
                            logger.info(f"Processing district {district['name']} ({i+1}/{len(district_links)})")
                            
                            # Click on the district link
                            self.driver.get(self.url)  # Go back to main page
                            time.sleep(2)
                            
                            # Re-select options for this district
                            self._select_all_districts_radio()
                            time.sleep(2)
                            
                            # Find and click the district link
                            district_link_element = self.driver.find_element(By.XPATH, f"//a[contains(text(), '{district['name']}')]")
                            district_link_element.click()
                            time.sleep(3)
                            
                            # Extract data from district page
                            data = self._extract_table_data_selenium()
                            
                            # Add district and financial year info to each record
                            for record in data:
                                record['district_name'] = district['name']
                                record['financial_year'] = self.financial_year
                            
                            # Save the data
                            if data:
                                self.save_data(data)
                                total_records += len(data)
                            
                            # Add delay between districts
                            time.sleep(2)
                            
                        except Exception as e:
                            logger.error(f"Error processing district {district['name']}: {e}")
                            continue
                
            finally:
                # Always cleanup the driver
                self._cleanup_driver()
            
            # Update report status based on results
            if total_records > 0:
                self.update_report_status(SCRAPER_STATUS['COMPLETED'])
                logger.info(f"Successfully scraped {total_records} records for financial year {self.financial_year}")
                return True
            else:
                self.update_report_status(SCRAPER_STATUS['FAILED'], "Failed to scrape any records")
                logger.error(f"Failed to scrape any records for financial year {self.financial_year}")
                return False
            
        except Exception as e:
            error_msg = str(e)
            logger.error(f"Error in scrape_data: {error_msg}")
            logger.error(traceback.format_exc())
            self.update_report_status(SCRAPER_STATUS['FAILED'], error_msg)
            self._cleanup_driver()
            return False

    def _select_month_radio(self) -> bool:
        """Select the 'Select Month' radio button"""
        try:
            # Based on debug output, the correct radio button is:
            # Radio 3: ID='ContentPlaceHolder1_RBtnLst_0', Name='ctl00$ContentPlaceHolder1$RBtnLst', Value='0', Selected=True, Label='Select Month'
            
            logger.info("Looking for 'Select Month' radio button with ID: ContentPlaceHolder1_RBtnLst_0")
            
            # The "Select Month" radio button has ID="ContentPlaceHolder1_RBtnLst_0" and value="0"
            try:
                select_month_radio = self.wait.until(
                    EC.presence_of_element_located((By.ID, "ContentPlaceHolder1_RBtnLst_0"))
                )
                
                logger.info(f"Found 'Select Month' radio button: ID={select_month_radio.get_attribute('id')}, Value={select_month_radio.get_attribute('value')}, Selected={select_month_radio.is_selected()}")
                
                if select_month_radio.is_selected():
                    logger.info("✓ 'Select Month' radio button is already selected")
                    return True
                else:
                    # Click the radio button
                    try:
                        # Scroll to element first
                        self.driver.execute_script("arguments[0].scrollIntoView(true);", select_month_radio)
                        time.sleep(1)
                        
                        # Try direct click
                        select_month_radio.click()
                        logger.info("✓ Selected 'Select Month' radio button")
                        time.sleep(1)
                        return True
                        
                    except ElementClickInterceptedException:
                        # Try JavaScript click if normal click fails
                        logger.info("Direct click failed, trying JavaScript click")
                        self.driver.execute_script("arguments[0].click();", select_month_radio)
                        logger.info("✓ Selected 'Select Month' radio button via JavaScript")
                        time.sleep(1)
                        return True
                        
            except (TimeoutException, NoSuchElementException) as e:
                logger.error(f"Could not find 'Select Month' radio button with ID 'ContentPlaceHolder1_RBtnLst_0': {e}")
                
                # Fallback: try by name and value
                logger.info("Trying fallback method: find by name and value")
                try:
                    radio_buttons = self.driver.find_elements(By.NAME, "ctl00$ContentPlaceHolder1$RBtnLst")
                    for radio in radio_buttons:
                        if radio.get_attribute('value') == '0':  # Value 0 = Select Month
                            if radio.is_selected():
                                logger.info("✓ 'Select Month' radio button is already selected (fallback method)")
                                return True
                            else:
                                radio.click()
                                logger.info("✓ Selected 'Select Month' radio button (fallback method)")
                                time.sleep(1)
                                return True
                    
                    logger.error("Could not find 'Select Month' radio button with fallback method")
                    return False
                    
                except Exception as e2:
                    logger.error(f"Fallback method also failed: {e2}")
                    return False
            
        except Exception as e:
            logger.error(f"Unexpected error in _select_month_radio: {e}")
            logger.error(traceback.format_exc())
            return False

    def _debug_month_radio_elements(self) -> None:
        """Debug method to find all radio button elements on the page"""
        try:
            logger.info("=== DEBUG: Searching for radio button elements ===")
            
            # Find all radio buttons
            all_radios = self.driver.find_elements(By.XPATH, "//input[@type='radio']")
            logger.info(f"Found {len(all_radios)} radio buttons on the page")
            
            for i, radio in enumerate(all_radios):
                try:
                    radio_id = radio.get_attribute('id') or 'No ID'
                    radio_name = radio.get_attribute('name') or 'No Name'
                    radio_value = radio.get_attribute('value') or 'No Value'
                    radio_text = radio.text or 'No Text'
                    is_selected = radio.is_selected()
                    
                    # Try to find associated label text
                    label_text = "No Label"
                    try:
                        # Look for label with for attribute
                        if radio_id != 'No ID':
                            label = self.driver.find_element(By.XPATH, f"//label[@for='{radio_id}']")
                            label_text = label.text.strip()
                    except:
                        try:
                            # Look for nearby text
                            parent = radio.find_element(By.XPATH, "./..")
                            label_text = parent.text.strip()
                        except:
                            pass
                    
                    logger.info(f"Radio {i+1}: ID='{radio_id}', Name='{radio_name}', Value='{radio_value}', Selected={is_selected}, Label='{label_text}'")
                    
                except Exception as e:
                    logger.debug(f"Error getting details for radio button {i+1}: {e}")
            
            # Also look for month-related elements
            logger.info("=== DEBUG: Looking for month-related elements ===")
            month_elements = self.driver.find_elements(By.XPATH, "//*[contains(@id, 'month') or contains(@name, 'month') or contains(text(), 'Month')]")
            for i, elem in enumerate(month_elements):
                try:
                    elem_tag = elem.tag_name
                    elem_id = elem.get_attribute('id') or 'No ID'
                    elem_name = elem.get_attribute('name') or 'No Name'
                    elem_text = elem.text.strip() if elem.text else 'No Text'
                    elem_type = elem.get_attribute('type') or 'No Type'
                    
                    logger.info(f"Month element {i+1}: Tag='{elem_tag}', ID='{elem_id}', Name='{elem_name}', Type='{elem_type}', Text='{elem_text}'")
                except Exception as e:
                    logger.debug(f"Error getting details for month element {i+1}: {e}")
                    
            logger.info("=== END DEBUG ===")
            
        except Exception as e:
            logger.error(f"Error in debug method: {e}")

    def _select_all_districts_radio(self) -> bool:
        """Select the 'All Districts' radio button"""
        try:
            # Debug district radio elements first
            self._debug_district_radio_elements()
            
            # Try multiple possible selectors for the "All Districts" radio button
            possible_selectors = [
                ("ID", "ContentPlaceHolder1_rdbuttondistrict_0"),
                ("ID", "rdbuttondistrict_0"),
                ("NAME", "ctl00$ContentPlaceHolder1$rdbuttondistrict"),
                ("XPATH", "//input[@type='radio' and @value='0' and contains(@id, 'rdbuttondistrict')]"),
                ("XPATH", "//input[@type='radio' and contains(@id, 'rdbuttondistrict_0')]"),
                ("XPATH", "//input[@value='0' and contains(@name, 'rdbuttondistrict')]"),
                ("CSS", "input[type='radio'][value='0'][id*='district']"),
                ("XPATH", "//span[contains(text(), 'All Districts')]/input[@type='radio']"),
                ("XPATH", "//label[contains(text(), 'All Districts')]/input[@type='radio']"),
                ("XPATH", "//input[@type='radio'][following-sibling::text()[contains(., 'All Districts')] or preceding-sibling::text()[contains(., 'All Districts')]]")
            ]
            
            for selector_type, selector_value in possible_selectors:
                try:
                    logger.info(f"Trying district selector: {selector_type} = {selector_value}")
                    
                    if selector_type == "ID":
                        element = self.wait.until(EC.presence_of_element_located((By.ID, selector_value)))
                    elif selector_type == "NAME":
                        # For radio buttons with name, we need to find the right value
                        elements = self.driver.find_elements(By.NAME, selector_value)
                        element = None
                        for elem in elements:
                            if elem.get_attribute('value') == '0':
                                element = elem
                                break
                        if not element:
                            continue
                    elif selector_type == "XPATH":
                        element = self.wait.until(EC.presence_of_element_located((By.XPATH, selector_value)))
                    elif selector_type == "CSS":
                        element = self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, selector_value)))
                    else:
                        continue
                    
                    if element:
                        logger.info(f"Found district element with {selector_type}: {selector_value}")
                        
                        # Check if already selected
                        if element.is_selected():
                            logger.info("✓ 'All Districts' radio button already selected")
                            return True
                        
                        # Try to click the element
                        try:
                            # Scroll to element first
                            self.driver.execute_script("arguments[0].scrollIntoView(true);", element)
                            time.sleep(1)
                            
                            # Try direct click
                            element.click()
                            logger.info("✓ Selected 'All Districts' radio button")
                            time.sleep(1)
                            return True
                            
                        except ElementClickInterceptedException:
                            # Try JavaScript click if normal click fails
                            logger.info("Direct click failed, trying JavaScript click")
                            self.driver.execute_script("arguments[0].click();", element)
                            logger.info("✓ Selected 'All Districts' radio button via JavaScript")
                            time.sleep(1)
                            return True
                
                except (TimeoutException, NoSuchElementException):
                    logger.debug(f"District selector {selector_type}={selector_value} not found, trying next...")
                    continue
                except Exception as e:
                    logger.debug(f"Error with district selector {selector_type}={selector_value}: {e}")
                    continue
            
            logger.error("Could not find 'All Districts' radio button with any selector")
            return False
            
        except Exception as e:
            logger.error(f"Unexpected error in _select_all_districts_radio: {e}")
            logger.error(traceback.format_exc())
            return False

    def _debug_district_radio_elements(self) -> None:
        """Debug method to find all district-related radio button elements"""
        try:
            logger.info("=== DEBUG: Searching for district radio button elements ===")
            
            # Look for district-related elements
            district_elements = self.driver.find_elements(By.XPATH, "//*[contains(@id, 'district') or contains(@name, 'district') or contains(text(), 'District')]")
            for i, elem in enumerate(district_elements):
                try:
                    elem_tag = elem.tag_name
                    elem_id = elem.get_attribute('id') or 'No ID'
                    elem_name = elem.get_attribute('name') or 'No Name'
                    elem_text = elem.text.strip() if elem.text else 'No Text'
                    elem_type = elem.get_attribute('type') or 'No Type'
                    elem_value = elem.get_attribute('value') or 'No Value'
                    is_selected = elem.is_selected() if elem_type == 'radio' else 'N/A'
                    
                    logger.info(f"District element {i+1}: Tag='{elem_tag}', ID='{elem_id}', Name='{elem_name}', Type='{elem_type}', Value='{elem_value}', Selected={is_selected}, Text='{elem_text}'")
                except Exception as e:
                    logger.debug(f"Error getting details for district element {i+1}: {e}")
                    
            logger.info("=== END DISTRICT DEBUG ===")
            
        except Exception as e:
            logger.error(f"Error in district debug method: {e}")

    def _select_month_dropdown(self, month_value: str) -> bool:
        """Select month from dropdown"""
        try:
            # Debug dropdown elements first
            self._debug_dropdown_elements()
            
            # Try multiple possible selectors for the month dropdown
            possible_selectors = [
                ("ID", "ContentPlaceHolder1_DDmonth"),
                ("ID", "DDmonth"),
                ("NAME", "ctl00$ContentPlaceHolder1$DDmonth"),
                ("XPATH", "//select[contains(@id, 'DDmonth')]"),
                ("XPATH", "//select[contains(@name, 'DDmonth')]"),
                ("CSS", "select[id*='DDmonth']"),
                ("XPATH", "//select[contains(@id, 'month')]")
            ]
            
            for selector_type, selector_value in possible_selectors:
                try:
                    logger.info(f"Trying dropdown selector: {selector_type} = {selector_value}")
                    
                    if selector_type == "ID":
                        dropdown_element = self.wait.until(EC.presence_of_element_located((By.ID, selector_value)))
                    elif selector_type == "NAME":
                        dropdown_element = self.wait.until(EC.presence_of_element_located((By.NAME, selector_value)))
                    elif selector_type == "XPATH":
                        dropdown_element = self.wait.until(EC.presence_of_element_located((By.XPATH, selector_value)))
                    elif selector_type == "CSS":
                        dropdown_element = self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, selector_value)))
                    else:
                        continue
                    
                    if dropdown_element:
                        logger.info(f"Found dropdown with {selector_type}: {selector_value}")
                        
                        # Create Select object and try to select the month
                        month_dropdown = Select(dropdown_element)
                        
                        # Debug available options
                        options = month_dropdown.options
                        logger.info(f"Available options in dropdown: {[opt.text + ' (value=' + opt.get_attribute('value') + ')' for opt in options]}")
                        
                        # Try to select by value
                        try:
                            month_dropdown.select_by_value(month_value)
                            logger.info(f"✓ Selected month {month_value} from dropdown by value")
                            time.sleep(2)
                            return True
                        except Exception as e:
                            logger.debug(f"Could not select by value {month_value}: {e}")
                            
                            # Try to select by visible text (month name)
                            month_names = {
                                '01': 'January', '02': 'February', '03': 'March', '04': 'April',
                                '05': 'May', '06': 'June', '07': 'July', '08': 'August',
                                '09': 'September', '10': 'October', '11': 'November', '12': 'December'
                            }
                            
                            if month_value in month_names:
                                try:
                                    month_dropdown.select_by_visible_text(month_names[month_value])
                                    logger.info(f"✓ Selected month {month_names[month_value]} from dropdown by text")
                                    time.sleep(2)
                                    return True
                                except Exception as e2:
                                    logger.debug(f"Could not select by text {month_names[month_value]}: {e2}")
                            
                            # Try to find option by partial text match
                            for option in options:
                                option_text = option.text.strip().lower()
                                option_value = option.get_attribute('value')
                                
                                if (option_value == month_value or 
                                    month_value in option_value or
                                    (month_value in month_names and month_names[month_value].lower() in option_text)):
                                    try:
                                        option.click()
                                        logger.info(f"✓ Selected month option: {option.text} (value={option_value})")
                                        time.sleep(2)
                                        return True
                                    except Exception as e3:
                                        logger.debug(f"Could not click option {option.text}: {e3}")
                
                except (TimeoutException, NoSuchElementException):
                    logger.debug(f"Dropdown selector {selector_type}={selector_value} not found, trying next...")
                    continue
                except Exception as e:
                    logger.debug(f"Error with dropdown selector {selector_type}={selector_value}: {e}")
                    continue
            
            logger.error(f"Could not find or select month dropdown with value {month_value}")
            return False
            
        except Exception as e:
            logger.error(f"Unexpected error in _select_month_dropdown: {e}")
            logger.error(traceback.format_exc())
            return False

    def _debug_dropdown_elements(self) -> None:
        """Debug method to find all dropdown elements on the page"""
        try:
            logger.info("=== DEBUG: Searching for dropdown elements ===")
            
            # Find all select elements
            all_selects = self.driver.find_elements(By.TAG_NAME, "select")
            logger.info(f"Found {len(all_selects)} select dropdowns on the page")
            
            for i, select_elem in enumerate(all_selects):
                try:
                    select_id = select_elem.get_attribute('id') or 'No ID'
                    select_name = select_elem.get_attribute('name') or 'No Name'
                    
                    # Get options
                    dropdown = Select(select_elem)
                    options = dropdown.options
                    option_texts = [opt.text + ' (value=' + (opt.get_attribute('value') or 'No Value') + ')' for opt in options[:5]]  # First 5 options
                    if len(options) > 5:
                        option_texts.append(f"... and {len(options) - 5} more options")
                    
                    logger.info(f"Dropdown {i+1}: ID='{select_id}', Name='{select_name}', Options={option_texts}")
                    
                except Exception as e:
                    logger.debug(f"Error getting details for dropdown {i+1}: {e}")
                    
            logger.info("=== END DROPDOWN DEBUG ===")
            
        except Exception as e:
            logger.error(f"Error in dropdown debug method: {e}")

    def _save_page_source(self, filename: str) -> None:
        """Save current page source for debugging"""
        try:
            with open(filename, 'w', encoding='utf-8') as f:
                f.write(self.driver.page_source)
            logger.info(f"Page source saved to {filename}")
        except Exception as e:
            logger.error(f"Error saving page source: {e}")

    def _verify_page_selections(self, month_name: str) -> None:
        """Verify that correct options are selected"""
        try:
            # Check "Select Month" radio button (ContentPlaceHolder1_RBtnLst_0 with value="0")
            select_month_radio = self.driver.find_element(By.ID, "ContentPlaceHolder1_RBtnLst_0")
            if select_month_radio.is_selected():
                logger.info(f"✓ 'Select Month' is correctly selected for {month_name}")
            else:
                logger.warning(f"✗ 'Select Month' is not selected for {month_name}")
            
            # Check "Till Date" radio button (should NOT be selected)
            till_date_radio = self.driver.find_element(By.ID, "ContentPlaceHolder1_RBtnLst_1")
            if till_date_radio.is_selected():
                logger.warning(f"✗ 'Till Date' is selected instead of 'Select Month' for {month_name}")
            else:
                logger.info(f"✓ 'Till Date' is correctly NOT selected for {month_name}")
            
            # Check "All Districts" radio button
            all_districts_radio = self.driver.find_element(By.ID, "ContentPlaceHolder1_rdbuttondistrict_0")
            if all_districts_radio.is_selected():
                logger.info(f"✓ 'All Districts' is correctly selected for {month_name}")
            else:
                logger.warning(f"✗ 'All Districts' is not selected for {month_name}")
            
            # Check selected month in dropdown
            month_dropdown_element = self.driver.find_element(By.ID, "ContentPlaceHolder1_DDmonth")
            month_dropdown = Select(month_dropdown_element)
            selected_option = month_dropdown.first_selected_option
            logger.info(f"Selected month in dropdown: {selected_option.text} for {month_name}")
            
        except NoSuchElementException as e:
            logger.error(f"Error verifying page selections: {e}")

    def _get_district_links(self) -> List[Dict[str, str]]:
        """Get district links from the current page"""
        try:
            district_links = []
            
            # Find all district links in the table
            # Look for links in the second column of the data table
            district_link_elements = self.driver.find_elements(By.XPATH, "//table//tr//td[2]//a")
            
            for link_element in district_link_elements:
                district_name = link_element.text.strip()
                if district_name and district_name.lower() != 'total':
                    district_links.append({
                        'name': district_name,
                        'element': link_element
                    })
            
            logger.info(f"Found {len(district_links)} district links")
            return district_links
            
        except Exception as e:
            logger.error(f"Error getting district links: {e}")
            return []

    def _extract_table_data_selenium(self) -> List[Dict[str, Any]]:
        """Extract data from the HTML table using Selenium"""
        try:
            # Wait for table to be present
            tables = self.wait.until(
                EC.presence_of_all_elements_located((By.TAG_NAME, "table"))
            )
            
            if len(tables) < 2:
                logger.error("Could not find data table")
                return []
            
            # Use the second table for this report
            table = tables[1]
            
            # Get the page source and parse with BeautifulSoup for easier data extraction
            page_source = self.driver.page_source
            soup = BeautifulSoup(page_source, 'html.parser')
            
            # Find the same table in BeautifulSoup
            soup_tables = soup.find_all('table', self.table_identifier)
            if not soup_tables or len(soup_tables) < 2:
                logger.error("Could not find data table in BeautifulSoup")
                return []
            
            soup_table = soup_tables[1]
            
            # Extract data from table rows
            data = []
            rows = soup_table.find_all('tr')[self.skip_rows:]  # Skip header rows
            
            # Get URL parameters from current page
            current_url = self.driver.current_url
            parsed_url = urlparse(current_url)
            params = parse_qs(parsed_url.query)
            
            for row in rows:
                cells = row.find_all('td')
                
                # Skip rows with insufficient cells
                if len(cells) < len(self.column_mappings):
                    continue
                
                # Skip total rows
                row_text = cells[1].text.strip().lower() if len(cells) > 1 else ""
                if 'total' in row_text:
                    continue
                
                # Initialize row data with URL parameters
                row_data = {
                    'state_name': params.get('state_name', [''])[0],
                    'state_code': params.get('state_code', [''])[0],
                    'district_name': params.get('district_name', [''])[0] if 'district_name' in params else '',
                    'district_code': params.get('district_code', [''])[0] if 'district_code' in params else '',
                    'financial_year': self.financial_year
                }
                
                # Extract data from each cell
                for col_idx, cell in enumerate(cells):
                    str_idx = str(col_idx)
                    if str_idx in self.column_mappings:
                        col_config = self.column_mappings[str_idx]
                        col_name = col_config.get('name')
                        col_type = col_config.get('type', 'string')
                        
                        value = cell.text.strip()
                        
                        # Convert value based on type
                        if col_type == 'integer':
                            value = self.convert_to_int(value)
                        elif col_type == 'float':
                            value = self.convert_to_float(value)
                        
                        row_data[col_name] = value
                
                # Add created_at timestamp
                row_data['created_at'] = datetime.now()
                data.append(row_data)
            
            logger.info(f"Extracted {len(data)} records from table")
            return data
            
        except Exception as e:
            logger.error(f"Error extracting table data: {e}")
            logger.error(traceback.format_exc())
            return []

    # Database and utility methods (same as original)
    def save_data(self, data: List[Dict[str, Any]]) -> bool:
        """Save scraped data to database"""
        if not data:
            logger.warning("No data to save")
            return False
        
        try:
            result = self.db.insert_data(self.table_name, data)
            if result:
                logger.info(f"Successfully saved {len(data)} records to {self.table_name}")
            else:
                logger.error(f"Failed to save {len(data)} records to {self.table_name}")
            return result
            
        except Exception as e:
            logger.error(f"Error saving data: {e}")
            logger.error(traceback.format_exc())
            return False

    def create_table_from_schema(self) -> bool:
        """Create or verify table using schema"""
        try:
            if not self.schema:
                logger.error("No schema defined in configuration")
                return False
            
            # Execute the schema SQL to create table if not exists
            result = self.db.execute_query(self.schema)
            if result:
                logger.info(f"Successfully created/verified table {self.table_name}")
            else:
                logger.error(f"Failed to create table {self.table_name}")
            return result
            
        except Exception as e:
            logger.error(f"Error creating table: {e}")
            logger.error(traceback.format_exc())
            return False

    def update_report_status(self, status: str, error_message: Optional[str] = None) -> None:
        """Update report status in database"""
        try:
            result = self.db.update_report_status(self.report_id, status, error_message)
            if result:
                logger.info(f"Updated report {self.report_id} status to: {status}")
            else:
                logger.error(f"Failed to update report {self.report_id} status to: {status}")
        except Exception as e:
            logger.error(f"Error updating report status: {e}")
            logger.error(traceback.format_exc())

    def convert_to_int(self, value: str) -> int:
        """Convert string to integer, handling special cases"""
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