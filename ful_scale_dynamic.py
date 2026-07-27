from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.options import Options
from selenium.common.exceptions import TimeoutException, NoSuchElementException, WebDriverException
import time
import logging
from datetime import datetime
from typing import Dict, List, Optional
import pandas as pd
import json
import psycopg2
from psycopg2.extras import RealDictCursor, execute_values
from contextlib import contextmanager
from config import DB_CONFIG, LOGGING_CONFIG, SCRAPER_CONFIG, get_financial_year

class MGNREGARawScraper:
    """
    MGNREGA scraper with session management for raw data extraction and direct PostgreSQL upload
    """
    
    def __init__(self, headless=True, delay_seconds=2):
        self.state_code = "17"
        self.state_name = "MADHYA PRADESH"
        self.digest = "gmXxZNfffqy8d/MJnoYdCA"
        self.base_url = "https://nreganarep.nic.in/netnrega/dynamic_work_details.aspx"
        self.delay_seconds = delay_seconds
        self.headless = headless
        
        # Session management
        self.session_start_time = None
        self.max_session_duration = 3600  # 1 hour in seconds
        self.restart_count = 0
        self.max_restarts = 10
        
        # Setup logging
        logging.basicConfig(
            level=getattr(logging, LOGGING_CONFIG['level']),
            format=LOGGING_CONFIG['format'],
            filename=LOGGING_CONFIG['filename']
        )
        self.logger = logging.getLogger(__name__)
        
        # Initialize driver
        self.driver = None
        self.wait = None
        self._setup_new_session()
        
        # Initialize database
        self._init_database()
        
        # Progress tracking
        self.stats = {
            'districts_processed': 0,
            'blocks_processed': 0,
            'panchayats_processed': 0,
            'panchayats_with_data': 0,
            'total_work_records': 0,
            'records_uploaded_to_db': 0,
            'errors': 0,
            'session_restarts': 0,
            'start_time': datetime.now()
        }
        
        # Work statuses to exclude
        self.excluded_statuses = ['DELETED', 'SUSPENDED', 'Deleted', 'Suspended', 'deleted', 'suspended']
        
        self.logger.info(f"Initialized MGNREGA Raw Data Scraper for {self.state_name}")
    
    def _init_database(self):
        """Initialize PostgreSQL database and create table if not exists"""
        try:
            with self.get_db_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute('''
                        CREATE TABLE IF NOT EXISTS mgnrega_work_data (
                            id SERIAL PRIMARY KEY,
                            state VARCHAR(100),
                            state_code VARCHAR(10),
                            district VARCHAR(100),
                            district_code VARCHAR(10),
                            block VARCHAR(100),
                            block_code VARCHAR(10),
                            panchayat_name VARCHAR(200),
                            row_number INTEGER,
                            column_6_work_status VARCHAR(100),
                            column_10_work_category VARCHAR(200),
                            column_12_work_type VARCHAR(200),
                            extracted_at TIMESTAMP,
                            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                        )
                    ''')
                    
                    # Create indexes for better query performance
                    cursor.execute('''
                        CREATE INDEX IF NOT EXISTS idx_mgnrega_work_state_district 
                        ON mgnrega_work_data (state_code, district_code)
                    ''')
                    
                    cursor.execute('''
                        CREATE INDEX IF NOT EXISTS idx_mgnrega_work_panchayat 
                        ON mgnrega_work_data (panchayat_name)
                    ''')
                    
                    cursor.execute('''
                        CREATE INDEX IF NOT EXISTS idx_mgnrega_work_status 
                        ON mgnrega_work_data (column_6_work_status)
                    ''')
                    
                    conn.commit()
                    
                self.logger.info(f"✅ PostgreSQL database initialized: {DB_CONFIG['host']}/{DB_CONFIG['database']}")
        except Exception as e:
            self.logger.error(f"❌ Database initialization failed: {e}")
            raise
    
    @contextmanager
    def get_db_connection(self):
        """Context manager for PostgreSQL database connections"""
        conn = None
        try:
            conn = psycopg2.connect(**DB_CONFIG)
            yield conn
        except Exception as e:
            if conn:
                conn.rollback()
            self.logger.error(f"❌ Database error: {e}")
            raise
        finally:
            if conn:
                conn.close()
    
    def upload_to_database(self, records: List[Dict]):
        """Upload records directly to PostgreSQL database using batch insert"""
        if not records:
            return 0
        
        try:
            with self.get_db_connection() as conn:
                with conn.cursor() as cursor:
                    
                    insert_query = '''
                        INSERT INTO mgnrega_work_data (
                            state, state_code, district, district_code, block, block_code,
                            panchayat_name, row_number,
                            column_6_work_status, column_10_work_category, column_12_work_type,
                            extracted_at
                        ) VALUES %s
                    '''
                    
                    data_tuples = [
                        (
                            record['State'],
                            record['State_Code'],
                            record['District'],
                            record['District_Code'],
                            record['Block'],
                            record['Block_Code'],
                            record['Panchayat_Name'],
                            record['Row_Number'],
                            record['Column_6_Work_Status'],
                            record['Column_10_Work_Category'],
                            record['Column_12_Work_Type'],
                            record['Extracted_At']
                        )
                        for record in records
                    ]
                    
                    # Use execute_values for efficient batch insert
                    execute_values(cursor, insert_query, data_tuples, page_size=1000)
                    conn.commit()
                    
                    uploaded_count = len(data_tuples)
                    self.stats['records_uploaded_to_db'] += uploaded_count
                    
                    self.logger.info(f"✅ Uploaded {uploaded_count} records to PostgreSQL")
                    return uploaded_count
                    
        except Exception as e:
            self.logger.error(f"❌ Database upload failed: {e}")
            return 0
    
    def _setup_new_session(self):
        """Setup new Chrome WebDriver session"""
        
        # Close existing session if any
        if self.driver:
            try:
                self.driver.quit()
            except:
                pass
        
        chrome_options = Options()
        
        if self.headless:
            chrome_options.add_argument("--headless")
        
        # Enhanced stability options
        chrome_options.add_argument("--no-sandbox")
        chrome_options.add_argument("--disable-dev-shm-usage")
        chrome_options.add_argument("--disable-gpu")
        chrome_options.add_argument("--window-size=1920,1080")
        chrome_options.add_argument("--disable-blink-features=AutomationControlled")
        chrome_options.add_argument("--disable-extensions")
        chrome_options.add_argument("--disable-plugins")
        chrome_options.add_argument("--disable-images")  # Faster loading
        chrome_options.add_argument("--disable-javascript")  # Only if not needed
        chrome_options.add_argument(f"--user-agent={SCRAPER_CONFIG['USER_AGENT']}")
        
        # Memory management
        chrome_options.add_argument("--memory-pressure-off")
        chrome_options.add_argument("--max_old_space_size=4096")
        
        try:
            self.driver = webdriver.Chrome(options=chrome_options)
            self.wait = WebDriverWait(self.driver, SCRAPER_CONFIG['TIMEOUT'])
            self.session_start_time = time.time()
            self.restart_count += 1
            self.stats['session_restarts'] += 1
            self.logger.info(f"✅ New Chrome session #{self.restart_count} initialized")
            return True
        except Exception as e:
            self.logger.error(f"❌ Failed to initialize Chrome WebDriver: {e}")
            return False
    
    def _check_session_health(self):
        """Check if current session is healthy and restart if needed"""
        
        try:
            # Check if session exists
            if not self.driver:
                self.logger.warning("⚠️ No driver session, creating new one")
                return self._setup_new_session()
            
            # Check session age
            if self.session_start_time:
                session_age = time.time() - self.session_start_time
                if session_age > self.max_session_duration:
                    self.logger.warning(f"⚠️ Session expired ({session_age:.0f}s), restarting")
                    return self._setup_new_session()
            
            # Test session with simple command
            try:
                self.driver.current_url
                return True
            except WebDriverException:
                self.logger.warning("⚠️ Session unhealthy, restarting")
                return self._setup_new_session()
                
        except Exception as e:
            self.logger.error(f"❌ Session check failed: {e}")
            return self._setup_new_session()
    
    def _safe_navigate_to_portal(self, year=None, max_retries=None):
        """Navigate to portal with retry logic"""
        
        if year is None:
            year = get_financial_year()
        if max_retries is None:
            max_retries = SCRAPER_CONFIG['MAX_RETRIES']
        
        for attempt in range(max_retries):
            try:
                # Check session health first
                if not self._check_session_health():
                    if self.restart_count > self.max_restarts:
                        self.logger.error("❌ Too many session restarts, aborting")
                        return False
                    continue
                
                url = f"{self.base_url}?page=S&lflag=eng&state_name={self.state_name}&state_code={self.state_code}&fin_year={year}&source=national&Digest={self.digest}"
                
                self.driver.get(url)
                time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                
                # Wait for key element
                self.wait.until(EC.presence_of_element_located((By.ID, "ddl_dist")))
                return True
                
            except WebDriverException as e:
                self.logger.warning(f"⚠️ Navigation attempt {attempt + 1} failed: {e}")
                if attempt < max_retries - 1:
                    self._setup_new_session()
                    time.sleep(5)
                else:
                    return False
            except Exception as e:
                self.logger.error(f"❌ Navigation error: {e}")
                return False
        
        return False
    
    def get_all_districts(self, year=None):
        """Get all districts with retry logic"""
        
        if year is None:
            year = get_financial_year()
            
        self.logger.info("🏛️ Fetching all districts...")
        
        if not self._safe_navigate_to_portal(year):
            return {}
        
        try:
            district_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_dist"))
            )
            
            select = Select(district_dropdown)
            options = select.options
            
            districts = {}
            for option in options:
                value = option.get_attribute("value")
                text = option.text.strip()
                
                if value and value != "Select" and text:
                    districts[value] = text
            
            self.logger.info(f"✅ Found {len(districts)} districts")
            return districts
            
        except Exception as e:
            self.logger.error(f"❌ Error fetching districts: {e}")
            return {}
    
    def get_blocks(self, district_code: str, year=None):
        """Get all blocks for a district with retry logic"""
        
        if year is None:
            year = get_financial_year()
        
        if not self._safe_navigate_to_portal(year):
            return {}
        
        try:
            # Select district
            district_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_dist"))
            )
            select = Select(district_dropdown)
            select.select_by_value(district_code)
            time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
            
            # Wait for block dropdown
            block_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_blk"))
            )
            self.wait.until(lambda driver: len(Select(block_dropdown).options) > 1)
            
            select = Select(block_dropdown)
            options = select.options
            
            blocks = {}
            for option in options:
                value = option.get_attribute("value")
                text = option.text.strip()
                
                if value and value != "ALL" and text and text != "ALL":
                    blocks[value] = text
            
            return blocks
            
        except Exception as e:
            self.logger.error(f"❌ Error fetching blocks for district {district_code}: {e}")
            self.stats['errors'] += 1
            return {}
    
    def get_panchayats(self, district_code: str, block_code: str, year=None):
        """Get all panchayats for a block with retry logic"""
        
        if year is None:
            year = get_financial_year()
        
        if not self._safe_navigate_to_portal(year):
            return {}
        
        try:
            # Select district
            district_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_dist"))
            )
            select = Select(district_dropdown)
            select.select_by_value(district_code)
            time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
            
            # Select block
            block_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_blk"))
            )
            self.wait.until(lambda driver: len(Select(block_dropdown).options) > 1)
            select = Select(block_dropdown)
            select.select_by_value(block_code)
            time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
            
            # Wait for panchayat dropdown
            panchayat_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_pan"))
            )
            self.wait.until(lambda driver: len(Select(panchayat_dropdown).options) > 1)
            
            select = Select(panchayat_dropdown)
            options = select.options
            
            panchayats = {}
            for option in options:
                value = option.get_attribute("value")
                text = option.text.strip()
                
                if value and value != "ALL" and text and text != "ALL":
                    panchayats[value] = text
            
            return panchayats
            
        except Exception as e:
            self.logger.error(f"❌ Error fetching panchayats for block {block_code}: {e}")
            self.stats['errors'] += 1
            return {}
    
    def get_work_statuses(self):
        """Get all work statuses excluding Deleted and Suspended"""
        
        if not self._safe_navigate_to_portal():
            return []
        
        try:
            work_status_ids = ["Ddlwork_status", "ddl_work_status", "ctl00_ContentPlaceHolder1_Ddlwork_status"]
            
            for status_id in work_status_ids:
                try:
                    work_status_dropdown = self.driver.find_element(By.ID, status_id)
                    select = Select(work_status_dropdown)
                    
                    statuses = []
                    for option in select.options:
                        value = option.get_attribute("value")
                        text = option.text.strip()
                        
                        if value and text:
                            # Include ALL statuses for comprehensive data collection
                            statuses.append((value, text))
                    
                    self.logger.info(f"✅ Found {len(statuses)} work statuses (including all)")
                    return statuses
                    
                except NoSuchElementException:
                    continue
            
            return []
            
        except Exception as e:
            self.logger.error(f"❌ Error fetching work statuses: {e}")
            return []
    
    def analyze_panchayat_works(self, district_code: str, district_name: str,
                              block_code: str, block_name: str,
                              panchayat_code: str, panchayat_name: str, year=None):
        """Analyze works for a specific panchayat using ALL work status"""
        
        if year is None:
            year = get_financial_year()
        
        if not self._safe_navigate_to_portal(year):
            return []
        
        try:
            # Navigate through hierarchy
            # Select district
            district_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_dist"))
            )
            select = Select(district_dropdown)
            select.select_by_value(district_code)
            time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
            
            # Select block
            block_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_blk"))
            )
            self.wait.until(lambda driver: len(Select(block_dropdown).options) > 1)
            select = Select(block_dropdown)
            select.select_by_value(block_code)
            time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
            
            # Select panchayat
            panchayat_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_pan"))
            )
            self.wait.until(lambda driver: len(Select(panchayat_dropdown).options) > 1)
            select = Select(panchayat_dropdown)
            select.select_by_value(panchayat_code)
            time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
            
            # Set Work Status to "ALL"
            try:
                work_status_ids = ["Ddlwork_status", "ddl_work_status", "ctl00_ContentPlaceHolder1_Ddlwork_status"]
                
                for status_id in work_status_ids:
                    try:
                        work_status_dropdown = self.driver.find_element(By.ID, status_id)
                        select = Select(work_status_dropdown)
                        
                        # Select "ALL" to get all work statuses in one request
                        for option in select.options:
                            if option.text.upper() == "ALL" or option.get_attribute("value").upper() == "ALL":
                                select.select_by_value(option.get_attribute("value"))
                                break
                        break
                        
                    except NoSuchElementException:
                        continue
                
                time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                
            except Exception as e:
                self.logger.debug(f"ℹ️ Work Status selection: {e}")
                return []
            
            # Find and click submit button
            submit_button = None
            button_ids = ["Button1", "ContentPlaceHolder1_Button1", "ctl00_ContentPlaceHolder1_Button1"]
            
            for button_id in button_ids:
                try:
                    submit_button = self.driver.find_element(By.ID, button_id)
                    if submit_button.is_enabled():
                        break
                except NoSuchElementException:
                    continue
            
            if not submit_button:
                try:
                    submit_button = self.driver.find_element(By.XPATH, "//input[@type='submit' and @value='Submit']")
                except NoSuchElementException:
                    return []
            
            # Click submit
            self.driver.execute_script("arguments[0].click();", submit_button)
            
            # Wait for results
            time.sleep(5)
            
            # Check for results
            page_source = self.driver.page_source
            
            if "No Records Found" in page_source or "No data found" in page_source:
                return []
            
            # Find work table
            tables = self.driver.find_elements(By.TAG_NAME, "table")
            work_table = None
            max_columns = 0
            
            for table in tables:
                try:
                    rows = table.find_elements(By.TAG_NAME, "tr")
                    if len(rows) > 5:
                        first_row = rows[0]
                        cells = first_row.find_elements(By.TAG_NAME, "td")
                        if not cells:
                            cells = first_row.find_elements(By.TAG_NAME, "th")
                        
                        if len(cells) > max_columns:
                            max_columns = len(cells)
                            work_table = table
                            
                except Exception:
                    continue
            
            if not work_table:
                return []
            
            # Extract raw data
            panchayat_results = self.extract_raw_data(
                work_table, district_code, district_name, 
                block_code, block_name, panchayat_code, panchayat_name
            )
            
            # Upload to database immediately
            if panchayat_results:
                uploaded_count = self.upload_to_database(panchayat_results)
                if uploaded_count > 0:
                    self.logger.debug(f"📤 Uploaded {uploaded_count} records for {panchayat_name}")
            
            return panchayat_results
            
        except Exception as e:
            self.logger.error(f"❌ Error analyzing panchayat {panchayat_name}: {e}")
            self.stats['errors'] += 1
            return []
    
    def extract_raw_data(self, table, district_code: str, district_name: str,
                        block_code: str, block_name: str, 
                        panchayat_code: str, panchayat_name: str):
        """Extract raw data from columns 6, 10, and 12 only"""
        
        try:
            rows = table.find_elements(By.TAG_NAME, "tr")
            data_rows = rows[3:] if len(rows) > 3 else []
            
            results = []
            
            for row_index, row in enumerate(data_rows, 1):
                cells = row.find_elements(By.TAG_NAME, "td")
                cell_texts = [cell.text.strip() for cell in cells]
                
                if len(cell_texts) < 12:
                    continue
                
                try:
                    # Extract only columns 6, 10, 12
                    col6 = cell_texts[5] if len(cell_texts) > 5 else ''   # Column 6 - Work Status
                    col10 = cell_texts[9] if len(cell_texts) > 9 else ''  # Column 10 - Work Category
                    col12 = cell_texts[11] if len(cell_texts) > 11 else '' # Column 12 - Work Type
                    
                    # Skip empty rows
                    if not col6 or col6 in ['', '-', 'N/A']:
                        continue
                    
                    # Create individual record for each row
                    record = {
                        'State': self.state_name,
                        'State_Code': self.state_code,
                        'District': district_name,
                        'District_Code': district_code,
                        'Block': block_name,
                        'Block_Code': block_code,
                        'Panchayat_Name': panchayat_name,
                        'Row_Number': row_index,
                        'Column_6_Work_Status': col6,
                        'Column_10_Work_Category': col10,
                        'Column_12_Work_Type': col12,
                        'Extracted_At': datetime.now().isoformat()
                    }
                    
                    results.append(record)
                    
                except Exception as e:
                    self.logger.debug(f"Error processing row {row_index}: {e}")
                    continue
            
            if results:
                self.stats['total_work_records'] += len(results)
            
            return results
            
        except Exception as e:
            self.logger.error(f"❌ Error extracting raw data for panchayat {panchayat_name}: {e}")
            self.stats['errors'] += 1
            return []
    
    def print_progress(self):
        """Print current progress"""
        elapsed = datetime.now() - self.stats['start_time']
        elapsed_str = str(elapsed).split('.')[0]
        
        print(f"\n📊 PROGRESS UPDATE")
        print(f"⏱️  Runtime: {elapsed_str}")
        print(f"🔄 Session Restarts: {self.stats['session_restarts']}")
        print(f"🏛️  Districts: {self.stats['districts_processed']}")
        print(f"🏘️  Blocks: {self.stats['blocks_processed']}")
        print(f"🏡 Panchayats: {self.stats['panchayats_processed']} (with data: {self.stats['panchayats_with_data']})")
        print(f"📄 Work Records: {self.stats['total_work_records']}")
        print(f"📤 DB Records: {self.stats['records_uploaded_to_db']}")
        print(f"❌ Errors: {self.stats['errors']}")
        
        if self.stats['panchayats_processed'] > 0:
            success_rate = (self.stats['panchayats_with_data'] / self.stats['panchayats_processed']) * 100
            print(f"✅ Success Rate: {success_rate:.1f}%")
    
    def scrape_all_panchayats(self, year=None):
        """Scrape ALL panchayats using ALL work status with direct DB upload"""
        
        if year is None:
            year = get_financial_year()
        
        print("🚀 MGNREGA RAW DATA SCRAPER WITH POSTGRESQL DATABASE")
        print("=" * 80)
        print(f"📅 Financial Year: {year}")
        print(f"🗄️  Database: {DB_CONFIG['host']}/{DB_CONFIG['database']}")
        print("📋 Using ALL work statuses in single request per panchayat")
        
        # Get all districts
        districts = self.get_all_districts(year)
        if not districts:
            self.logger.error("❌ Could not fetch districts")
            return []
        
        print(f"🏛️ Processing {len(districts)} districts...")
        
        try:
            for dist_idx, (district_code, district_name) in enumerate(districts.items(), 1):
                print(f"\n🏛️ [{dist_idx}/{len(districts)}] District: {district_name}")
                self.stats['districts_processed'] += 1
                
                # Check session health before each district
                if not self._check_session_health():
                    print(f"   ⚠️ Session restart failed, skipping district")
                    continue
                
                try:
                    blocks = self.get_blocks(district_code, year)
                    if not blocks:
                        print(f"   ⚠️ No blocks found")
                        continue
                    
                    print(f"   🏘️ Found {len(blocks)} blocks")
                    
                    for block_idx, (block_code, block_name) in enumerate(blocks.items(), 1):
                        print(f"     🏘️ [{block_idx}/{len(blocks)}] Block: {block_name}")
                        self.stats['blocks_processed'] += 1
                        
                        try:
                            panchayats = self.get_panchayats(district_code, block_code, year)
                            if not panchayats:
                                print(f"       ⚠️ No panchayats found")
                                continue
                            
                            print(f"       🏛️ Found {len(panchayats)} panchayats")
                            
                            for gp_idx, (panchayat_code, panchayat_name) in enumerate(panchayats.items(), 1):
                                self.stats['panchayats_processed'] += 1
                                
                                try:
                                    # Single request to get all work statuses for this panchayat
                                    panchayat_results = self.analyze_panchayat_works(
                                        district_code, district_name,
                                        block_code, block_name,
                                        panchayat_code, panchayat_name,
                                        year
                                    )
                                    
                                    if panchayat_results:
                                        self.stats['panchayats_with_data'] += 1
                                        print(f"         ✅ {panchayat_name[:30]} - {len(panchayat_results)} records uploaded")
                                    else:
                                        print(f"         ℹ️ {panchayat_name[:30]} - No data")
                                    
                                    time.sleep(1)  # Rate limiting between panchayats
                                    
                                except Exception as e:
                                    print(f"         ❌ {panchayat_name[:30]} - Error")
                                    self.stats['errors'] += 1
                                    continue
                        
                        except Exception as e:
                            print(f"     ❌ Block error: {str(e)[:50]}...")
                            continue
                
                except Exception as e:
                    print(f"   ❌ District error: {str(e)[:50]}...")
                    continue
                
                # Progress update every district
                if self.stats['districts_processed'] % 5 == 0:
                    self.print_progress()
        
        except KeyboardInterrupt:
            print("\n⚠️ INTERRUPTED BY USER")
        except Exception as e:
            print(f"\n❌ FATAL ERROR: {e}")
        
        self.print_progress()
        return self.stats['records_uploaded_to_db']
    
    def export_db_to_csv(self, filename_prefix="mgnrega_raw_export"):
        """Export PostgreSQL database contents to CSV"""
        try:
            with self.get_db_connection() as conn:
                df = pd.read_sql_query(
                    "SELECT * FROM mgnrega_work_data ORDER BY id", 
                    conn
                )
                
                if df.empty:
                    print("📭 No data found in database")
                    return None
                
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                csv_filename = f"{filename_prefix}_{timestamp}.csv"
                
                # Remove id and created_at columns for export
                export_df = df.drop(['id', 'created_at'], axis=1, errors='ignore')
                export_df.to_csv(csv_filename, index=False, encoding='utf-8')
                
                print(f"💾 Database exported to: {csv_filename}")
                print(f"📊 Total records exported: {len(export_df)}")
                
                return csv_filename
                
        except Exception as e:
            self.logger.error(f"❌ Database export failed: {e}")
            return None
    
    def get_db_stats(self):
        """Get database statistics"""
        try:
            with self.get_db_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute("""
                        SELECT 
                            COUNT(*) as total_records,
                            COUNT(DISTINCT district) as unique_districts,
                            COUNT(DISTINCT block) as unique_blocks,
                            COUNT(DISTINCT panchayat_name) as unique_panchayats,
                            COUNT(DISTINCT column_6_work_status) as unique_work_statuses,
                            MIN(created_at) as earliest_record,
                            MAX(created_at) as latest_record
                        FROM mgnrega_work_data
                    """)
                    stats = cursor.fetchone()
                    return dict(stats)
        except Exception as e:
            self.logger.error(f"❌ Error getting database stats: {e}")
            return {}
    
    def close(self):
        """Close browser"""
        if self.driver:
            try:
                self.driver.quit()
                self.logger.info("🔒 Browser closed")
            except:
                pass


def main():
    """Main function for RAW DATA EXTRACTION WITH POSTGRESQL"""
    
    print("🚀 MGNREGA RAW DATA SCRAPER WITH POSTGRESQL DATABASE")
    print("⚠️  This will scrape ALL panchayats using ALL work statuses in single requests")
    print("⚠️  Data will be uploaded directly to PostgreSQL database as extracted")
    print(f"🗄️  Database: {DB_CONFIG['host']}/{DB_CONFIG['database']}")
    
    response = input("\n❓ Continue? (yes/no): ")
    if response.lower() not in ['yes', 'y']:
        print("❌ Cancelled")
        return
    
    # Optional: Custom financial year
    current_fy = get_financial_year()
    year_input = input(f"📅 Financial year (press Enter for current {current_fy}): ").strip()
    if not year_input:
        year_input = current_fy
    
    scraper = MGNREGARawScraper(headless=True, delay_seconds=SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
    
    try:
        total_records = scraper.scrape_all_panchayats(year=year_input)
        
        if total_records > 0:
            print(f"\n🎯 SUCCESS! {total_records} records uploaded to PostgreSQL database")
            
            # Show database statistics
            db_stats = scraper.get_db_stats()
            if db_stats:
                print(f"\n📈 DATABASE STATISTICS:")
                print(f"📊 Total records: {db_stats.get('total_records', 0)}")
                print(f"🏛️ Unique districts: {db_stats.get('unique_districts', 0)}")
                print(f"🏘️ Unique blocks: {db_stats.get('unique_blocks', 0)}")
                print(f"🏡 Unique panchayats: {db_stats.get('unique_panchayats', 0)}")
                print(f"📋 Unique work statuses: {db_stats.get('unique_work_statuses', 0)}")
            
            # Optional: Export to CSV
            export_csv = input("📤 Export database to CSV? (yes/no): ")
            if export_csv.lower() in ['yes', 'y']:
                csv_file = scraper.export_db_to_csv()
                if csv_file:
                    print(f"✅ Data also exported to: {csv_file}")
        else:
            print("❌ No results obtained")
    
    except Exception as e:
        print(f"❌ Error: {e}")
        import traceback
        traceback.print_exc()
    
    finally:
        scraper.close()


if __name__ == "__main__":
    main()