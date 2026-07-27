import requests
from bs4 import BeautifulSoup
import logging
import time
from typing import Optional, List, Dict, Any
import warnings
from urllib.parse import urljoin
from config import SCRAPER_CONFIG
import traceback

class BaseScraper:
    def __init__(self, report_config: Dict[str, Any]):
        """
        Initialize base scraper with report configuration
        
        Args:
            report_config: Configuration dictionary containing:
                - Report_url: URL to scrape
                - scraper_config: Specific scraping configuration
                - Level: BLOCK or GRAMPANCHAYAT
                - other report metadata
        """
        # Setup logging
        self.logger = logging.getLogger(__name__)
        
        # Store full report configuration
        self.report_config = report_config
        
        # Extract and validate URL
        self.url = report_config.get('Report_url', '').strip()
        if not self.url:
            raise ValueError("Report URL is empty")
        
        # Initialize session with common headers
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': SCRAPER_CONFIG['USER_AGENT'],
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.5',
            'Connection': 'keep-alive'
        })
        
        # Store scraper configuration
        self.scraper_config = report_config.get('scraper_config', {})
        
        # Suppress HTTPS warnings
        warnings.filterwarnings('ignore', message='Unverified HTTPS request')
        requests.packages.urllib3.disable_warnings()

    def get_page_content(self, url: Optional[str] = None, max_retries: int = None) -> Optional[BeautifulSoup]:
        """
        Fetch page content with retry mechanism and error handling
        
        Args:
            url: URL to fetch (defaults to base URL if not provided)
            max_retries: Maximum number of retry attempts
        
        Returns:
            BeautifulSoup object of the page content or None on failure
        """
        current_url = url or self.url
        max_retries = max_retries or SCRAPER_CONFIG['MAX_RETRIES']
        
        for attempt in range(max_retries):
            try:
                # Log attempt
                self.logger.debug(f"Requesting URL (Attempt {attempt + 1}/{max_retries}): {current_url}")
                
                # Add delay between attempts
                if attempt > 0:
                    delay = SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'] * (2 ** attempt)
                    self.logger.debug(f"Waiting {delay:.2f} seconds before retry")
                    time.sleep(delay)
                
                # Make the request
                response = self.session.get(
                    current_url,
                    verify=False,
                    timeout=SCRAPER_CONFIG['TIMEOUT'],
                    allow_redirects=True
                )
                
                # Check for successful response
                response.raise_for_status()
                
                # Parse content
                soup = BeautifulSoup(response.text, 'html.parser')
                
                # Basic validation of parsed content
                if not soup.find():
                    raise ValueError("Parsed content appears to be empty")
                
                return soup
            
            except requests.HTTPError as e:
                self.logger.error(f"HTTP error occurred: {e.response.status_code} - {e.response.reason}")
                if e.response.status_code == 404:
                    return None
            
            except requests.ConnectionError:
                self.logger.error(f"Connection error occurred for URL: {current_url}")
            
            except requests.Timeout:
                self.logger.error(f"Request timed out for URL: {current_url}")
            
            except requests.RequestException as e:
                self.logger.error(f"Request failed: {str(e)}")
            
            except Exception as e:
                self.logger.error(f"Unexpected error: {str(e)}")
            
            if attempt == max_retries - 1:
                self.logger.error(f"Max retries ({max_retries}) reached for URL: {current_url}")
        
        return None

    def convert_to_int(self, value: str) -> int:
        """
        Convert string to integer safely
        
        Args:
            value: String to convert
        
        Returns:
            Converted integer or 0 if conversion fails
        """
        try:
            # Remove non-digit characters except minus sign
            cleaned = ''.join(c for c in str(value) if c.isdigit() or c == '-')
            return int(cleaned) if cleaned else 0
        except (ValueError, TypeError, AttributeError):
            return 0

    def convert_to_float(self, value: str) -> float:
        """
        Convert string to float safely
        
        Args:
            value: String to convert
        
        Returns:
            Converted float or 0.0 if conversion fails
        """
        try:
            # Remove commas and other non-numeric characters except decimal point and minus
            cleaned = ''.join(c for c in str(value) if c.isdigit() or c in '.-')
            return float(cleaned) if cleaned else 0.0
        except (ValueError, TypeError, AttributeError):
            return 0.0

    def get_absolute_url(self, relative_url: str) -> str:
        """
        Convert relative URL to absolute URL
        
        Args:
            relative_url: Relative URL to convert
        
        Returns:
            Absolute URL
        """
        return urljoin(self.url, relative_url)

    def clean_text(self, text: str) -> str:
        """
        Clean and standardize text values
        
        Args:
            text: Text to clean
        
        Returns:
            Cleaned text
        """
        if not text:
            return ""
        
        # Remove extra whitespace and normalize
        cleaned = " ".join(text.strip().split())
        return cleaned

    def validate_config(self):
        """
        Validate base configuration
        
        Raises:
            ValueError if required configuration is missing
        """
        required_fields = ['Report_url', 'Level', 'table_name', 'Schema']
        for field in required_fields:
            if not self.report_config.get(field):
                raise ValueError(f"Missing required field: {field}")
        
        if self.report_config['Level'] not in ['BLOCK', 'PANCHAYAT']:
            raise ValueError(f"Invalid Level value: {self.report_config['Level']}")

    def log_error(self, message: str, error: Exception) -> None:
        """
        Log error message and exception details
        
        Args:
            message: Error message to log
            error: Exception object
        """
        self.logger.error(f"{message}: {str(error)}")
        self.logger.error(traceback.format_exc())