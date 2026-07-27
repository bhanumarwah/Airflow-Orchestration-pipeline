from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.options import Options
from selenium.common.exceptions import TimeoutException, NoSuchElementException
import time
import logging
from datetime import datetime
from typing import Dict, List, Optional
import pandas as pd
import json
from collections import defaultdict
from database import Database  # Import the database module

class MGNREGAFullScraper:
    """
    MGNREGA scraper that extracts specific columns (1,2,3,4,5,6,10,12) 
    and groups by columns 6,10,12 for panchayat-level analysis
    FULL PRODUCTION VERSION - scrapes ALL panchayats and saves to database
    """
    
    def __init__(self, headless=True, delay_seconds=2):
        self.state_code = "17"
        self.state_name = "MADHYA PRADESH"
        self.digest = "gmXxZNfffqy8d/MJnoYdCA"
        self.base_url = "https://mnregaweb4.dord.gov.in/netnregarep/dynamic_work_details.aspx"
        self.delay_seconds = delay_seconds
        
        # Database configuration
        self.table_name = "mgnrega_madhya_pradesh_works_2025"
        self.db = Database()
        self.batch_size = 1000  # Insert data in batches
        
        # Setup logging
        logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
        self.logger = logging.getLogger(__name__)
        
        # Setup Chrome driver
        self.setup_driver(headless)
        
        # Store all results
        self.all_results = []
        
        # Progress tracking
        self.stats = {
            'districts_processed': 0,
            'blocks_processed': 0,
            'panchayats_processed': 0,
            'panchayats_with_data': 0,
            'total_work_groups': 0,
            'total_db_inserts': 0,
            'errors': 0,
            'start_time': datetime.now()
        }
        
        self.logger.info(f"Initialized MGNREGA scraper for {self.state_name}")
        self.logger.info(f"Target table: {self.table_name}")
    
    def setup_driver(self, headless=True):
        """Setup Chrome WebDriver with appropriate options"""
        
        chrome_options = Options()
        
        if headless:
            chrome_options.add_argument("--headless")
        
        # Add other useful options for stability
        chrome_options.add_argument("--no-sandbox")
        chrome_options.add_argument("--disable-dev-shm-usage")
        chrome_options.add_argument("--disable-gpu")
        chrome_options.add_argument("--window-size=1920,1080")
        chrome_options.add_argument("--disable-blink-features=AutomationControlled")
        chrome_options.add_argument("--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
        
        try:
            self.driver = webdriver.Chrome(options=chrome_options)
            self.wait = WebDriverWait(self.driver, 30)
            self.logger.info("Chrome WebDriver initialized successfully")
        except Exception as e:
            self.logger.error(f"Failed to initialize Chrome WebDriver: {e}")
            raise
    
    def initialize_database_table(self):
        """Initialize database table with predefined schema"""
        try:
            # Create table with predefined schema
            create_table_query = f'''
                CREATE TABLE IF NOT EXISTS "{self.table_name}" (
                    id SERIAL PRIMARY KEY,
                    "State" VARCHAR(100),
                    "State_Code" VARCHAR(10),
                    "District" VARCHAR(100),
                    "District_Code" VARCHAR(10),
                    "Block" VARCHAR(100),
                    "Block_Code" VARCHAR(10),
                    "Panchayat_Name" VARCHAR(200),
                    "Work_Status" VARCHAR(100),
                    "Work_Category" VARCHAR(100),
                    "Work_Type" VARCHAR(200),
                    "Total_Work" INTEGER,
                    "Analyzed_At" TIMESTAMP,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE("State_Code", "District_Code", "Block_Code", "Panchayat_Name", "Work_Status", "Work_Category", "Work_Type")
                );
            '''
            
            success = self.db.execute_query(create_table_query)
            if success:
                self.logger.info(f"Database table '{self.table_name}' initialized successfully")
            else:
                self.logger.error("Failed to initialize database table")
            
            return success
            
        except Exception as e:
            self.logger.error(f"Error initializing database: {e}")
            return False
    
    def save_to_database(self, data_batch: List[Dict], batch_type: str = "batch"):
        """Save data batch to database"""
        if not data_batch:
            return True
            
        try:
            success = self.db.insert_data(self.table_name, data_batch)
            if success:
                self.stats['total_db_inserts'] += len(data_batch)
                self.logger.info(f"Saved {len(data_batch)} records to database ({batch_type})")
            else:
                self.logger.error(f"Failed to save {len(data_batch)} records to database")
                self.stats['errors'] += 1
            return success
        except Exception as e:
            self.logger.error(f"Database save error: {e}")
            self.stats['errors'] += 1
            return False
    
    def save_batch_to_db(self):
        """Save current batch to database and clear memory"""
        if not self.all_results:
            return True
            
        try:
            success = self.save_to_database(self.all_results, "batch")
            if success:
                self.all_results.clear()  # Clear memory after successful save
            return success
        except Exception as e:
            self.logger.error(f"Error saving batch to database: {e}")
            return False
    
    def navigate_to_portal(self, year="2025-2026"):
        """Navigate to the MGNREGA portal"""
        
        url = f"{self.base_url}?page=S&lflag=eng&state_name={self.state_name}&state_code={self.state_code}&fin_year={year}&source=national&Digest={self.digest}"
        
        self.logger.debug("Navigating to portal...")
        self.driver.get(url)
        
        # Wait for page to load
        time.sleep(self.delay_seconds)
        
        try:
            self.wait.until(EC.presence_of_element_located((By.ID, "ddl_dist")))
            return True
        except TimeoutException:
            self.logger.error("Portal failed to load")
            return False
    
    def get_all_districts(self, year="2025-2026"):
        """Get all districts"""
        
        self.logger.info("Fetching all districts...")
        
        if not self.navigate_to_portal(year):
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
            
            self.logger.info(f"Found {len(districts)} districts")
            return districts
            
        except Exception as e:
            self.logger.error(f"Error fetching districts: {e}")
            return {}
    
    def get_blocks(self, district_code: str, year="2025-2026"):
        """Get all blocks for a district"""
        
        self.logger.debug(f"Fetching blocks for district {district_code}...")
        
        if not self.navigate_to_portal(year):
            return {}
        
        try:
            # Select district
            district_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_dist"))
            )
            select = Select(district_dropdown)
            select.select_by_value(district_code)
            time.sleep(self.delay_seconds)
            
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
            
            self.logger.debug(f"Found {len(blocks)} blocks")
            return blocks
            
        except Exception as e:
            self.logger.error(f"Error fetching blocks: {e}")
            self.stats['errors'] += 1
            return {}
    
    def get_panchayats(self, district_code: str, block_code: str, year="2025-2026"):
        """Get all panchayats for a block"""
        
        self.logger.debug(f"Fetching panchayats for block {block_code}...")
        
        if not self.navigate_to_portal(year):
            return {}
        
        try:
            # Select district
            district_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_dist"))
            )
            select = Select(district_dropdown)
            select.select_by_value(district_code)
            time.sleep(self.delay_seconds)
            
            # Select block
            block_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_blk"))
            )
            self.wait.until(lambda driver: len(Select(block_dropdown).options) > 1)
            select = Select(block_dropdown)
            select.select_by_value(block_code)
            time.sleep(self.delay_seconds)
            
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
            
            self.logger.debug(f"Found {len(panchayats)} panchayats")
            return panchayats
            
        except Exception as e:
            self.logger.error(f"Error fetching panchayats: {e}")
            self.stats['errors'] += 1
            return {}
    
    def analyze_panchayat_works(self, district_code: str, district_name: str,
                              block_code: str, block_name: str,
                              panchayat_code: str, panchayat_name: str, year="2025-2026"):
        """Analyze works for a specific panchayat with targeted column extraction"""
        
        self.logger.debug(f"Analyzing panchayat: {panchayat_name}")
        
        if not self.navigate_to_portal(year):
            return []
        
        try:
            # Navigate through hierarchy
            # Select district
            district_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_dist"))
            )
            select = Select(district_dropdown)
            select.select_by_value(district_code)
            time.sleep(self.delay_seconds)
            
            # Select block
            block_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_blk"))
            )
            self.wait.until(lambda driver: len(Select(block_dropdown).options) > 1)
            select = Select(block_dropdown)
            select.select_by_value(block_code)
            time.sleep(self.delay_seconds)
            
            # Select panchayat
            panchayat_dropdown = self.wait.until(
                EC.presence_of_element_located((By.ID, "ddl_pan"))
            )
            self.wait.until(lambda driver: len(Select(panchayat_dropdown).options) > 1)
            select = Select(panchayat_dropdown)
            select.select_by_value(panchayat_code)
            time.sleep(self.delay_seconds)
            
            # Set Work Status to "All"
            try:
                work_status_ids = ["Ddlwork_status", "ddl_work_status", "ctl00_ContentPlaceHolder1_Ddlwork_status"]
                
                for status_id in work_status_ids:
                    try:
                        work_status_dropdown = self.driver.find_element(By.ID, status_id)
                        select = Select(work_status_dropdown)
                        
                        # Select "ALL"
                        for option in select.options:
                            if option.text.upper() == "ALL" or option.get_attribute("value").upper() == "ALL":
                                select.select_by_value(option.get_attribute("value"))
                                break
                        break
                        
                    except NoSuchElementException:
                        continue
                
                time.sleep(self.delay_seconds)
                
            except Exception as e:
                self.logger.debug(f"Work Status selection: {e}")
            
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
                    self.logger.error("Could not find submit button")
                    return []
            
            # Click submit
            self.driver.execute_script("arguments[0].click();", submit_button)
            
            # Wait for results
            self.wait.until(lambda driver: driver.execute_script("return document.readyState") == "complete")
            time.sleep(3)
            
            # Check for results
            page_source = self.driver.page_source
            
            if "No Records Found" in page_source or "No data found" in page_source:
                self.logger.debug(f"No work records found for panchayat {panchayat_name}")
                return []
            
            # Find work table (look for the table with the most columns)
            tables = self.driver.find_elements(By.TAG_NAME, "table")
            work_table = None
            max_columns = 0
            
            for table in tables:
                try:
                    rows = table.find_elements(By.TAG_NAME, "tr")
                    if len(rows) > 5:  # Should have header + data rows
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
                self.logger.debug(f"No work table found for panchayat {panchayat_name}")
                return []
            
            # Extract targeted columns and group data
            panchayat_results = self.extract_targeted_columns_and_group(
                work_table, district_code, district_name, 
                block_code, block_name, panchayat_code, panchayat_name
            )
            
            return panchayat_results
            
        except Exception as e:
            self.logger.error(f"Error analyzing panchayat {panchayat_name}: {e}")
            self.stats['errors'] += 1
            return []
    
    def extract_targeted_columns_and_group(self, table, district_code: str, district_name: str,
                                         block_code: str, block_name: str, 
                                         panchayat_code: str, panchayat_name: str):
        """Extract specific columns (1,2,3,4,5,6,10,12) and group by columns 6,10,12"""
        
        try:
            rows = table.find_elements(By.TAG_NAME, "tr")
            
            # Skip header rows (usually first 2-3 rows contain headers)
            data_rows = rows[3:] if len(rows) > 3 else []
            
            # Group works by (col6, col10, col12) - Work Status, Work Category, Work Type
            work_groups = defaultdict(int)
            valid_works = 0
            
            for row_idx, row in enumerate(data_rows):
                cells = row.find_elements(By.TAG_NAME, "td")
                cell_texts = [cell.text.strip() for cell in cells]
                
                # Need at least 12 columns for our target columns
                if len(cell_texts) < 12:
                    continue
                
                # Extract targeted columns (convert to 0-based indexing)
                # Column 1,2,3,4,5,6,10,12 = Index 0,1,2,3,4,5,9,11
                try:
                    col6 = cell_texts[5] if len(cell_texts) > 5 else ''  # Work Status
                    col10 = cell_texts[9] if len(cell_texts) > 9 else '' # Work Category
                    col12 = cell_texts[11] if len(cell_texts) > 11 else '' # Work Type
                    
                    # Check if this is a valid work row (has meaningful data)
                    if not col6 or col6 in ['', '-', 'N/A']:
                        continue
                    
                    valid_works += 1
                    
                    # Group by columns 6, 10, 12 (Work Status, Work Category, Work Type)
                    group_key = (col6.strip(), col10.strip(), col12.strip())
                    work_groups[group_key] += 1
                    
                except Exception as e:
                    continue
            
            # Convert to result format
            results = []
            for (work_status, work_category, work_type), count in work_groups.items():
                results.append({
                    'State': self.state_name,
                    'State_Code': self.state_code,
                    'District': district_name,
                    'District_Code': district_code,
                    'Block': block_name,
                    'Block_Code': block_code,
                    'Panchayat_Name': panchayat_name,
                    'Work_Status': work_status,
                    'Work_Category': work_category,
                    'Work_Type': work_type,
                    'Total_Work': count,
                    'Analyzed_At': datetime.now().isoformat()
                })
            
            if results:
                self.stats['total_work_groups'] += len(results)
            
            return results
            
        except Exception as e:
            self.logger.error(f"Error extracting data for panchayat {panchayat_name}: {e}")
            self.stats['errors'] += 1
            return []
    
    def print_progress(self):
        """Print current progress"""
        elapsed = datetime.now() - self.stats['start_time']
        elapsed_str = str(elapsed).split('.')[0]
        
        print(f"\nPROGRESS UPDATE")
        print(f"Runtime: {elapsed_str}")
        print(f"Districts: {self.stats['districts_processed']}")
        print(f"Blocks: {self.stats['blocks_processed']}")
        print(f"Panchayats: {self.stats['panchayats_processed']} (with data: {self.stats['panchayats_with_data']})")
        print(f"Work Groups: {self.stats['total_work_groups']}")
        print(f"DB Records: {self.stats['total_db_inserts']}")
        print(f"Errors: {self.stats['errors']}")
        
        if self.stats['panchayats_processed'] > 0:
            success_rate = (self.stats['panchayats_with_data'] / self.stats['panchayats_processed']) * 100
            print(f"Success Rate: {success_rate:.1f}%")
    
    def scrape_all_panchayats(self, year="2025-2026"):
        """Scrape data for ALL panchayats - PRODUCTION VERSION with Database Integration"""
        
        print("MGNREGA PRODUCTION SCRAPER WITH DATABASE")
        print("=" * 80)
        print("Extracting columns: 1,2,3,4,5,6,10,12")
        print("Grouping by: Column 6 (Work Status) + Column 10 (Work Category) + Column 12 (Work Type)")
        print("Scope: ALL districts, ALL blocks, ALL panchayats")
        print(f"Database: {self.table_name}")
        print("=" * 80)
        
        # Initialize database
        if not self.initialize_database_table():
            self.logger.error("Failed to initialize database. Exiting.")
            return 0
        
        # Get all districts
        districts = self.get_all_districts(year)
        if not districts:
            self.logger.error("Could not fetch districts")
            return 0
        
        print(f"Processing {len(districts)} districts...")
        
        try:
            for dist_idx, (district_code, district_name) in enumerate(districts.items(), 1):
                print(f"\n[{dist_idx}/{len(districts)}] District: {district_name}")
                self.stats['districts_processed'] += 1
                
                try:
                    # Get blocks for this district
                    blocks = self.get_blocks(district_code, year)
                    if not blocks:
                        print(f"   No blocks found")
                        continue
                    
                    print(f"   Found {len(blocks)} blocks")
                    
                    for block_idx, (block_code, block_name) in enumerate(blocks.items(), 1):
                        print(f"     [{block_idx}/{len(blocks)}] Block: {block_name}")
                        self.stats['blocks_processed'] += 1
                        
                        try:
                            # Get panchayats for this block
                            panchayats = self.get_panchayats(district_code, block_code, year)
                            if not panchayats:
                                print(f"       No panchayats found")
                                continue
                            
                            print(f"       Found {len(panchayats)} panchayats")
                            
                            for gp_idx, (panchayat_code, panchayat_name) in enumerate(panchayats.items(), 1):
                                print(f"         [{gp_idx}/{len(panchayats)}] {panchayat_name[:50]}{'...' if len(panchayat_name) > 50 else ''}")
                                self.stats['panchayats_processed'] += 1
                                
                                try:
                                    # Analyze this panchayat
                                    panchayat_results = self.analyze_panchayat_works(
                                        district_code, district_name,
                                        block_code, block_name,
                                        panchayat_code, panchayat_name,
                                        year
                                    )
                                    
                                    if panchayat_results:
                                        self.all_results.extend(panchayat_results)
                                        self.stats['panchayats_with_data'] += 1
                                        print(f"           Found {len(panchayat_results)} work groups")
                                        
                                        # Save to database in batches for memory efficiency
                                        if len(self.all_results) >= self.batch_size:
                                            self.save_batch_to_db()
                                    else:
                                        print(f"           No works found")
                                    
                                    # Small delay to avoid overwhelming the server
                                    time.sleep(0.5)
                                    
                                except Exception as e:
                                    print(f"           Error: {str(e)[:100]}...")
                                    self.stats['errors'] += 1
                                    time.sleep(1)  # Longer delay on error
                                    continue
                        
                        except Exception as e:
                            print(f"     Block error: {str(e)[:100]}...")
                            self.stats['errors'] += 1
                            continue
                
                except Exception as e:
                    print(f"   District error: {str(e)[:100]}...")
                    self.stats['errors'] += 1
                    continue
                
                # Print progress every district
                self.print_progress()
                
                # Save remaining results to database every 5 districts for memory management
                if self.stats['districts_processed'] % 5 == 0 and self.all_results:
                    self.save_batch_to_db()
        
        except KeyboardInterrupt:
            print("\nINTERRUPTED BY USER")
            print("Saving current results to database...")
            if self.all_results:
                self.save_to_database(self.all_results, "final_save")
                self.all_results.clear()
            
        except Exception as e:
            print(f"\nFATAL ERROR: {e}")
            print("Saving current results to database...")
            if self.all_results:
                self.save_to_database(self.all_results, "final_save")
                self.all_results.clear()
        
        # Save any remaining results
        if self.all_results:
            self.save_to_database(self.all_results, "final_save")
            self.all_results.clear()
        
        # Final progress report
        self.print_progress()
        
        print(f"\nSCRAPING COMPLETE!")
        print(f"Total records saved to database: {self.stats['total_db_inserts']}")
        
        return self.stats['total_db_inserts']
    
    def close(self):
        """Close browser and database connections"""
        if hasattr(self, 'driver'):
            self.driver.quit()
            self.logger.info("Browser closed")
        
        if hasattr(self, 'db'):
            self.db.close()
            self.logger.info("Database connection closed")


def main():
    """Main function - Direct Production Run with Database"""
    
    print("MGNREGA PRODUCTION SCRAPER - DATABASE MODE")
    print("=" * 60)
    print("Direct production run - ALL panchayats")
    print("Real-time database insertion")
    print("=" * 60)
    
    print("Starting production scrape...")
    print("State: MADHYA PRADESH")
    print("Target Table: mgnrega_madhya_pradesh_works_2025")
    
    # Initialize and run scraper
    scraper = MGNREGAFullScraper(headless=True, delay_seconds=2)
    
    try:
        # Direct production run
        total_records = scraper.scrape_all_panchayats(year="2025-2026")
        
        print(f"\nPRODUCTION RUN COMPLETE!")
        print(f"Total records in database: {total_records}")
        print(f"Table: mgnrega_madhya_pradesh_works_2025")
        
    except Exception as e:
        print(f"Production Error: {e}")
    
    finally:
        scraper.close()


if __name__ == "__main__":
    main()