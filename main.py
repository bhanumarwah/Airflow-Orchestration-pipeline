import logging
import time 
import sys
import os
import traceback
from typing import Dict, Any, List, Optional
from datetime import datetime
import argparse
import re   
import requests 
from urllib.parse import urljoin, urlparse, parse_qs, urlencode, quote, quote_plus

from config import (
    LOGGING_CONFIG, 
    SCRAPER_STATUS, 
    get_financial_year,
    DB_CONFIG,
    SCRAPER_CONFIG, 
    SCRAPER_LEVELS
)
from report_scrapers import NREGAScraper
from mpr_scraper import MPRScraper
from work_demand_pattern import DemandEmploymentScraper
from age_report_scraper import AgeReportScraper
from workstatus_scraper import WorkStatusScraper
from workstatus_scraper_nwcw import WorkStatusScraperNWCW  # Import the new WorkStatus scraper
#from workstatus_scraper_consolidated_nwcw import WorkStatusScraperConsolidatedNWCW
from database import Database
from emp_pattern import DigestAwareEmploymentScraper
from gp_scraper1 import GPWithNoEmploymentSeleniumScraper

# Configure logging
logging.basicConfig(
    level=getattr(logging, LOGGING_CONFIG['level']),
    format=LOGGING_CONFIG['format'],
    filename=LOGGING_CONFIG['filename']
)

logger = logging.getLogger(__name__)

def check_table_has_data(db: Database, table_name: str, current_date : datetime, financial_year: str = None) -> bool:
    """
    Check if the specified table has any records for the current date
    
    Args:
        db: Database instance
        table_name: Name of the table to check
        financial_year: Financial year (kept for compatibility but not used)
        current_date: current date for which the data is to be processed
    
    Returns:
        bool: True if table has records for today's date, False otherwise
    """
    try:
        current_date = datetime.now().date()
        
        # Use CAST to ensure proper date comparison
        query = f"""
            SELECT COUNT(*) as count 
            FROM {table_name} 
            WHERE created_at::date = %s
        """
        result = db.fetch_one(query, [current_date])
            
        count = result.get('count', 0) if result else 0
        logger.info(f"Found {count} records in {table_name} for date {current_date}")
        return count > 0
        
    except Exception as e:
        logger.error(f"Error checking table data for {table_name}: {e}")
        return False

# def check_table_has_data(db: Database, table_name: str, financial_year: str = None) -> bool:
#     """
#     Check if the specified table has any records for the given financial year
    
#     Args:
#         db: Database instance
#         table_name: Name of the table to check
#         financial_year: Financial year to check for (optional)
    
#     Returns:
#         bool: True if table has records for the financial year, False otherwise
#     """
#     try:
#         if financial_year:
#             query = f"SELECT COUNT(*) as count FROM {table_name} WHERE financial_year = %s"
#             result = db.fetch_one(query, [financial_year])
#         else:
#             query = f"SELECT COUNT(*) as count FROM {table_name}"
#             result = db.fetch_one(query)
            
#         return result and result.get('count', 0) > 0
#     except Exception as e:
#         logger.error(f"Error checking table data for {table_name}: {e}")
#         return False

def get_pending_reports() -> List[Dict[str, Any]]:
    """
    Get list of reports that need to be processed
    
    Returns:
        List of report configurations from database
    """
    db = Database()
    try:
        query = """
            SELECT 
                id,
                "Report_name",
                "Report_url",
                "Level",
                table_name,
                "Schema",
                html_parser
            FROM nrega_report_records 
            WHERE status = 'IN_PROGRESS'
        """
        
        return db.fetch_all(query)
    except Exception as e:
        logger.error(f"Error getting reports: {e}")
        return []
    finally:
        db.close()

def validate_report_config(report: Dict[str, Any]) -> bool:
    """
    Validate report configuration
    
    Args:
        report: Report configuration dictionary
    
    Returns:
        bool: True if configuration is valid
    """
    required_fields = [
        'id', 'Report_name', 'Report_url', 'Level', 
        'table_name', 'Schema', 'html_parser'
    ]
    
    try:
        # Check for required fields
        for field in required_fields:
            if field not in report or not report[field]:
                logger.error(f"Missing required field: {field}")
                return False
        
        # Validate URL format
        try:
            result = urlparse(report['Report_url'])
            if not all([result.scheme, result.netloc]):
                logger.error("Invalid URL format")
                return False
        except Exception as e:
            logger.error(f"URL validation error: {e}")
            return False
        
        # Validate Level
        if report['Level'].upper() not in SCRAPER_LEVELS.values():
            logger.error(f"Invalid Level value: {report['Level']}")
            return False
        
        # Validate Schema
        if not report['Schema'].strip().startswith('CREATE TABLE'):
            logger.error("Invalid Schema format")
            return False
        
        # Validate html_parser
        try:
            if isinstance(report['html_parser'], str):
                import json
                json.loads(report['html_parser'])
        except Exception as e:
            logger.error(f"Invalid html_parser JSON: {e}")
            return False
        
        return True
        
    except Exception as e:
        logger.error(f"Configuration validation error: {e}")
        return False

def determine_scraper_type(report: Dict[str, Any]) -> str:
    """
    Determine which scraper to use based on the report characteristics
    
    Args:
        report: Report configuration dictionary
        
    Returns:
        str: Scraper type ('workstatus', 'mpr', 'age', 'nrega', 'gp_no_employment')
    """
    report_name = report.get('Report_name', '').lower()
    report_url = report.get('Report_url', '').lower()
    
    logger.info(f"Determining scraper type for report: {report_name}")
    logger.info(f"Report URL: {report_url}")
    
    # Check if it's a WorkStatus report (HIGHEST PRIORITY for your new scraper)
    if ('demand_emp_demand.aspx' in report_url or
        'employment demand' in report_name or
        'employment pattern' in report_name or
        'demand pattern' in report_name):
        logger.info("Selected Employment Demand scraper")
        return 'employment_demand'
    
    elif ('consolidated new work category wise' in report_name or 
      'consolidated nwcw' in report_name):
        logger.info("Selected Consolidated NWCW WorkStatus scraper")
        return 'workstatus_consolidated_nwcw'
    
    
    elif  ('new work category wise' in report_name or 
        'nwcw' in report_name):
        logger.info("Selected NWCW WorkStatus scraper")
        return 'workstatus_nwcw'
    
    
    elif ('work status' in report_name or
        'work_status_frame.aspx' in report_url or
        'workstatus' in report_name):
        logger.info("Selected WorkStatus scraper")
        return 'workstatus'
    
    # Check if it's a demand employment report
    if ('work demand pattern' in report_name or
        'employment demand' in report_name or
        'employment pattern' in report_name):
        logger.info("Selected NREGA scraper with demand employment handling")
        return 'nrega'
    
    # Check if it's a GP with no employment report
    if ('gp with no employment' in report_name or 
        'monthwise_nil_pd.aspx' in report_url or
        'nil employment' in report_name):
        logger.info("Selected GP No Employment scraper")
        return 'gp_no_employment'

    # Check if it's an MPR report
    if 'mpr' in report_name:
        logger.info("Selected MPR scraper")
        return 'mpr'
    
    # Check if it's an Age report
    if ('age' in report_name and 'registered' in report_name and 'employed' in report_name) or \
       'age_reg_emp.aspx' in report_url:
        logger.info("Selected Age scraper")
        return 'age'
    
    # Default to NREGA scraper
    logger.info("Selected NREGA scraper (default)")
    return 'nrega'

current_date = datetime.now().date()
def process_report(report: Dict[str, Any], current_date: datetime, financial_year : str) -> bool:
    """
    Process a single report
    
    Args:
        report: Report configuration
        current_date: current date to process
        financial_year: financial year to be processed
        
    Returns:
        bool: True if processing succeeded, False otherwise
    """
    db = None
    try:
        # Validate report configuration
        if not validate_report_config(report):
            logger.error(f"Invalid report configuration for report ID {report.get('id')}")
            return False

        db = Database()
        report_id = report['id']
        
        logger.info(f"Processing report with date: {current_date}")
        
        # Check if table already has data for this financial year
        # if check_table_has_data(db, report['table_name']):
        #     logger.info(f"Table {report['table_name']} already has data for today's date ({datetime.now().date()}). Skipping.")
        #     db.update_report_status(report_id, SCRAPER_STATUS['COMPLETED'])
        #     return True
        
        # Update status to IN_PROGRESS
        db.update_report_status(report_id, SCRAPER_STATUS['IN_PROGRESS'])
        
        # Special handling for reports that use direct URLs
        direct_url_reports = ['Status of Timely Payment Monitoring System', 'Nrega Employment Provided MPR']
        if report['Report_name'] in direct_url_reports:
            logger.info(f"Using direct URL for {report['Report_name']}: {report['Report_url']}")
        else:
            # Parse the existing URL and add/update the financial year parameter
            original_url = report['Report_url']
            logger.info(f"Original URL: {original_url}")
            
            parsed_url = urlparse(original_url)
            base_url = parsed_url.scheme + "://" + parsed_url.netloc + parsed_url.path
            
            # Preserve all existing query parameters
            query_params = parse_qs(parsed_url.query)
            
            # Update financial year parameter
            query_params['fin_year'] = [financial_year]
            
            # Remove any empty parameters
            query_params = {k: v for k, v in query_params.items() if v and v[0]}
            
            # Construct new URL preserving all parameters
            report['Report_url'] = base_url + '?' + urlencode(query_params, doseq=True)
            
            logger.info(f"Modified URL with financial year {financial_year}: {report['Report_url']}")
        
        # Add financial year to report configuration
        report['financial_year'] = financial_year
        
        # Determine scraper type
        scraper_type = determine_scraper_type(report)
        logger.info(f"Using {scraper_type.upper()} scraper for report: {report['Report_name']}")
        
        # Initialize appropriate scraper based on report type
        if scraper_type == 'employment_demand':
            logger.info("Initializing EmploymentDemandScraper")
            from emp_test1 import create_employment_demand_scraper
            scraper = create_employment_demand_scraper(report)
        
        elif scraper_type == 'workstatus_consolidated_nwcw':
            logger.info("Initializing WorkStatusScraperConsolidatedNWCW")
            from workstatus_scraper_consolidated_nwcw import WorkStatusScraperConsolidatedNWCW
            scraper = WorkStatusScraperConsolidatedNWCW(report)
        
        
        elif scraper_type == 'workstatus_nwcw':
            logger.info("Initializing WorkStatusScraperNWCW")
            from workstatus_scraper_nwcw import WorkStatusScraperNWCW
            scraper = WorkStatusScraperNWCW(report)
        
        elif scraper_type == 'workstatus':
            logger.info("Initializing WorkStatusScraper")
            scraper = WorkStatusScraper(report)
        elif scraper_type == 'gp_no_employment':
            logger.info("Initializing GPWithNoEmploymentScraper")
            scraper = GPWithNoEmploymentSeleniumScraper(report)
        elif scraper_type == 'mpr':
            logger.info("Initializing MPRScraper")
            scraper = MPRScraper(report)
        elif scraper_type == 'age':
            logger.info("Initializing AgeReportScraper")
            scraper = AgeReportScraper(report)
        else:
            logger.info("Initializing NREGAScraper (default)")
            scraper = NREGAScraper(report)
        
        # Add logging before scraping
        logger.info("Starting data scraping process")
        logger.info(f"Scraping at {report['Level']} level")
        
        # Scrape data
        logger.info(f"Starting data scraping for report {report_id}")
        success = scraper.scrape_data()
        
        if not success:
            error_msg = "Failed to scrape data"
            logger.error(error_msg)
            db.update_report_status(report_id, SCRAPER_STATUS['FAILED'], error_msg)
            return False
        
        # Verify data was inserted
        has_data = check_table_has_data(db, report['table_name'], financial_year, current_date)
        
        if has_data:
            db.update_report_status(report_id, SCRAPER_STATUS['COMPLETED'])
            logger.info(f"Successfully processed report {report_id}")
            return True
        else:
            error_msg = "No data was inserted into the table after scraping"
            db.update_report_status(report_id, SCRAPER_STATUS['NO_DATA'], error_msg)
            logger.error(f"No data inserted for report {report_id}")
            return False

    except Exception as e:
        error_msg = str(e)
        logger.error(f"Error processing report {report.get('id')}: {error_msg}")
        logger.error(traceback.format_exc())
        
        if db:
            db.update_report_status(report.get('id'), SCRAPER_STATUS['FAILED'], error_msg)
        return False
        
    finally:
        if db:
            db.close()

def setup_logging() -> None:
    """Configure logging settings"""
    try:
        # Create logs directory if it doesn't exist
        log_dir = os.path.dirname(LOGGING_CONFIG['filename'])
        if log_dir and not os.path.exists(log_dir):
            os.makedirs(log_dir)
        
        # Configure logging
        logging.basicConfig(
            level=getattr(logging, LOGGING_CONFIG['level']),
            format=LOGGING_CONFIG['format'],
            filename=LOGGING_CONFIG['filename']
        )
        
        # Add console handler
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        formatter = logging.Formatter(LOGGING_CONFIG['format'])
        console_handler.setFormatter(formatter)
        logging.getLogger('').addHandler(console_handler)
        
    except Exception as e:
        print(f"Error setting up logging: {e}")
        sys.exit(1)

def main():
    """Main function to run NREGA scraping process"""
    try:
        # Parse command line arguments
        parser = argparse.ArgumentParser(description='NREGA Report Scraper')
        parser.add_argument('--year', type=str, help='Financial year to process (format: YYYY-YYYY)')
        args = parser.parse_args()
    
        setup_logging()
        logger.info("Starting NREGA data scraping process")
        start_time = datetime.now()
        
        # Get financial year from arguments or use current
        financial_year = args.year
        if not financial_year:
            financial_year = get_financial_year()
        logger.info(f"Using financial year: {financial_year}")
        
        # Initialize counters and status tracking
        report_status = {
            'success': [],
            'failed': []
        }
        
        # Get pending reports
        reports = get_pending_reports()
        
        if not reports:
            logger.error("No reports found in database")
            return
        
        logger.info(f"Found {len(reports)} report(s) to process")
        
        # Process the reports
        for report in reports:
            try:
                logger.info(f"Processing report {report['id']}: {report['Report_name']} for financial year {financial_year}")
                
                # Pass financial year to the scraper
                success = process_report(report, current_date, financial_year)
                
                # Track status
                status_list = report_status['success'] if success else report_status['failed']
                status_list.append({
                    'id': report['id'],
                    'name': report['Report_name']
                })
                
                logger.info(f"Report {report['id']} processed: {'Success' if success else 'Failed'}")

                # Add delay between reports
                if report != reports[-1]:  # Skip delay after last report
                    time.sleep(SCRAPER_CONFIG['DELAY_BETWEEN_REQUESTS'])
                
            except Exception as e:
                logger.error(f"Error processing report {report['id']}: {str(e)}")
                logger.error(traceback.format_exc())
                report_status['failed'].append({
                    'id': report['id'],
                    'name': report['Report_name']
                })

    except Exception as e:
        logger.error(f"Error in main process: {str(e)}")
        logger.error(traceback.format_exc())

    finally:
        end_time = datetime.now()
        duration = end_time - start_time
        
        # Print summary report
        print("\n" + "="*80)
        print("FINAL PROCESSING SUMMARY")
        print("="*80)
        print(f"Total Reports Processed: {len(reports)}")
        print(f"Successfully Processed: {len(report_status['success'])}")
        print(f"Failed Processing: {len(report_status['failed'])}")
        
        if report_status['success']:
            print("\nSuccessfully Processed Reports:")
            print("-"*40)
            for report in report_status['success']:
                print(f"ID: {report['id']} - {report['name']}")
        
        if report_status['failed']:
            print("\nFailed Reports:")
            print("-"*40)
            for report in report_status['failed']:
                print(f"ID: {report['id']} - {report['name']}")
        
        print("\n" + "="*80)
        print(f"Total Processing Time: {duration}")
        print("="*80 + "\n")
        
        logger.info("Scraping process completed")

if __name__ == "__main__":
    main()