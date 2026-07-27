import requests
from bs4 import BeautifulSoup
import pandas as pd
import time
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.options import Options
from selenium.common.exceptions import TimeoutException, NoSuchElementException
import logging

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class NREGAWorkStatusScraper:
    def __init__(self, headless=True):
        """Initialize the scraper with Chrome WebDriver"""
        self.options = Options()
        if headless:
            self.options.add_argument('--headless')
        self.options.add_argument('--no-sandbox')
        self.options.add_argument('--disable-dev-shm-usage')
        self.options.add_argument('--disable-gpu')
        self.options.add_argument('--window-size=1920,1080')
        self.driver = None
        
    def start_driver(self):
        """Start the Chrome WebDriver"""
        try:
            self.driver = webdriver.Chrome(options=self.options)
            logger.info("WebDriver started successfully")
        except Exception as e:
            logger.error(f"Failed to start WebDriver: {e}")
            raise
    
    def close_driver(self):
        """Close the WebDriver"""
        if self.driver:
            self.driver.quit()
            logger.info("WebDriver closed")
    
    def scrape_work_status_report(self, url, timeout=30):
        """
        Scrape the Work Status report from the given URL
        
        Args:
            url (str): The URL of the Work Status report
            timeout (int): Maximum time to wait for elements
            
        Returns:
            pandas.DataFrame: Extracted table data
        """
        if not self.driver:
            self.start_driver()
            
        try:
            # Navigate to the main page
            logger.info(f"Navigating to: {url}")
            self.driver.get(url)
            
            # Wait for page to load
            WebDriverWait(self.driver, timeout).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            # Find and click the "Work Category Wise" radio button with value "WCW"
            logger.info("Looking for Work Category Wise radio button")
            try:
                wcw_radio = WebDriverWait(self.driver, timeout).until(
                    EC.element_to_be_clickable((By.XPATH, "//input[@type='radio' and @value='WCW']"))
                )
                wcw_radio.click()
                logger.info("Clicked Work Category Wise radio button")
                time.sleep(2)  # Wait for any dynamic content to load
            except TimeoutException:
                logger.warning("Work Category Wise radio button not found, continuing...")
            
            # Look for iframe with id "iframWCW"
            logger.info("Looking for iframe with id 'iframWCW'")
            try:
                iframe = WebDriverWait(self.driver, timeout).until(
                    EC.presence_of_element_located((By.ID, "iframWCW"))
                )
                logger.info("Found iframe, switching to it")
                self.driver.switch_to.frame(iframe)
            except TimeoutException:
                logger.warning("Iframe 'iframWCW' not found, working with main document")
            
            # Look for form with id "form1"
            logger.info("Looking for form with id 'form1'")
            try:
                form = WebDriverWait(self.driver, timeout).until(
                    EC.presence_of_element_located((By.ID, "form1"))
                )
                logger.info("Found form1")
            except TimeoutException:
                logger.warning("Form 'form1' not found")
            
            # Look for div with id "ContentPlaceHolder1_divFile"
            logger.info("Looking for div with id 'ContentPlaceHolder1_divFile'")
            try:
                div_file = WebDriverWait(self.driver, timeout).until(
                    EC.presence_of_element_located((By.ID, "ContentPlaceHolder1_divFile"))
                )
                logger.info("Found ContentPlaceHolder1_divFile")
            except TimeoutException:
                logger.error("ContentPlaceHolder1_divFile not found")
                return None
            
            # Find all tables within the div
            tables = div_file.find_elements(By.TAG_NAME, "table")
            logger.info(f"Found {len(tables)} tables in ContentPlaceHolder1_divFile")
            
            if len(tables) < 2:
                logger.error("Less than 2 tables found, cannot extract second table")
                return None
            
            # Extract the second table (index 1)
            target_table = tables[2]  # Second table
            
            # Get table HTML and parse with BeautifulSoup for better handling
            table_html = target_table.get_attribute('outerHTML')
            soup = BeautifulSoup(table_html, 'html.parser')
            table = soup.find('table')
            
            return self.parse_table_to_dataframe(table)
            
        except Exception as e:
            logger.error(f"Error during scraping: {e}")
            return None
        finally:
            # Switch back to default content if we were in an iframe
            try:
                self.driver.switch_to.default_content()
            except:
                pass
    
    def parse_table_to_dataframe(self, table):
        """
        Parse HTML table to pandas DataFrame
        
        Args:
            table (BeautifulSoup element): HTML table element
            
        Returns:
            pandas.DataFrame: Parsed table data
        """
        try:
            logger.info("Parsing table to DataFrame")
            
            # Find all rows
            rows = table.find_all('tr')
            
            if not rows:
                logger.error("No rows found in table")
                return None
            
            # Skip the first 4 rows as requested
            rows = rows[5:]
            logger.info(f"Skipped first 4 rows, remaining rows: {len(rows)}")
            
            if not rows:
                logger.error("No rows remaining after skipping first 4 rows")
                return None
            
            # Define which columns to extract (0-indexed)
            # Columns to extract: 0-4, 14-22, 26-37, 41-43, 47-55
            columns_to_extract = (
                list(range(0, 5)) +        # 0-4
                list(range(14, 23)) +      # 14-22
                list(range(26, 38)) +      # 26-37
                list(range(41, 44)) +      # 41-43
                list(range(47, 56))        # 47-55
            )
            
            logger.info(f"Will extract columns: {columns_to_extract}")
            
            # Extract headers from first row (assuming it contains headers)
            headers = []
            header_row = rows[0]
            header_cells = header_row.find_all(['th', 'td'])
            
            # Create headers for all columns first
            all_headers = []
            for i, cell in enumerate(header_cells):
                header_text = cell.get_text(strip=True)
                if not header_text:
                    header_text = f'Column_{i}'
                all_headers.append(header_text)
            
            # If we don't have enough columns, pad with generic names
            max_col_needed = max(columns_to_extract) if columns_to_extract else 0
            while len(all_headers) <= max_col_needed:
                all_headers.append(f'Column_{len(all_headers)}')
            
            # Extract only the headers for columns we want
            headers = [all_headers[i] for i in columns_to_extract if i < len(all_headers)]
            
            logger.info(f"Extracted {len(headers)} column headers")
            
            # Extract data rows (skip the header row we just processed)
            data_rows = []
            for row_idx, row in enumerate(rows[1:]):  # Skip header row
                cells = row.find_all(['td', 'th'])
                
                if cells:
                    # Extract all cell data first
                    all_row_data = []
                    for cell in cells:
                        # Handle cells with links - extract link text and URL if needed
                        link = cell.find('a')
                        if link:
                            cell_text = link.get_text(strip=True)
                        else:
                            cell_text = cell.get_text(strip=True)
                        
                        # Clean up the text (remove extra whitespace, <br> tags content)
                        cell_text = ' '.join(cell_text.split())
                        all_row_data.append(cell_text)
                    
                    # Pad row data if needed
                    while len(all_row_data) <= max_col_needed:
                        all_row_data.append('')
                    
                    # Extract only the columns we want
                    filtered_row_data = []
                    for col_idx in columns_to_extract:
                        if col_idx < len(all_row_data):
                            filtered_row_data.append(all_row_data[col_idx])
                        else:
                            filtered_row_data.append('')
                    
                    data_rows.append(filtered_row_data)
            
            logger.info(f"Extracted {len(data_rows)} data rows with {len(columns_to_extract)} columns each")
            
            # Create DataFrame
            if data_rows:
                df = pd.DataFrame(data_rows, columns=headers)
                logger.info(f"Created DataFrame with shape: {df.shape}")
                return df
            else:
                logger.error("No data rows found")
                return None
                
        except Exception as e:
            logger.error(f"Error parsing table: {e}")
            return None

def main():
    """Main function to demonstrate usage"""
    url = "nreganarep.nic.in/netnrega/Work_Status_Frame.aspx?page=s&lflag=eng&state_name=MADHYA+PRADESH&state_code=17&fin_year=2025-2026&source=national&Digest=C564str47dxzcQnGC0zgeQ"
    
    # Add https:// if not present
    if not url.startswith('http'):
        url = 'https://' + url
    
    # Create scraper instance
    scraper = NREGAWorkStatusScraper(headless=False)  # Set to True for headless mode
    
    try:
        # Scrape the report
        df = scraper.scrape_work_status_report(url)
        
        if df is not None:
            print("Successfully scraped the report!")
            print(f"DataFrame shape: {df.shape}")
            print("\nFirst few rows:")
            print(df.head())
            
            # Save to CSV
            output_file = 'nrega_work_status_report.csv'
            df.to_csv(output_file, index=False, encoding='utf-8')
            print(f"\nData saved to {output_file}")
            
        else:
            print("Failed to scrape the report")
            
    except Exception as e:
        print(f"Error: {e}")
    finally:
        scraper.close_driver()

if __name__ == "__main__":
    main()