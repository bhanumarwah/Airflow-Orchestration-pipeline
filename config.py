import os

# PostgreSQL Database Configuration
DB_CONFIG = {

    'host': os.getenv('DB_HOST', 'localhost'),
     'port': int(os.getenv('DB_PORT', 5432)),
     'database': os.getenv('DB_NAME', 'postgres'),
    # # 'schema':os.getenv('DB_SCHEMA','extract'),
     'user': os.getenv('DB_USER',  'postgres'),
     'password': os.getenv('DB_PASSWORD', '9wabiGe2vqmJleS')

}


# Logging Configuration
LOGGING_CONFIG = {
    'level': os.getenv('LOG_LEVEL', 'INFO'),
    'format': '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    'filename': os.getenv('LOG_FILE', 'nrega_scraper.log')
}

# Scraper Status Constants for nrega_report_records table
SCRAPER_STATUS = {
    'PENDING': 'PENDING',
    'IN_PROGRESS': 'IN_PROGRESS',
    'COMPLETED': 'COMPLETED',
    'FAILED': 'FAILED',
    'PARTIAL': 'PARTIAL',
    'NO_DATA': 'NO_DATA'
}

# Scraper Configuration
SCRAPER_CONFIG = {
    'MAX_RETRIES': int(os.getenv('MAX_RETRIES', 3)),
    'TIMEOUT': int(os.getenv('TIMEOUT', 30)),
    'DELAY_BETWEEN_REQUESTS': int(os.getenv('DELAY_BETWEEN_REQUESTS', 2)),
    'USER_AGENT': os.getenv('USER_AGENT', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36')
}

# Level Constants for nrega_report_records table
SCRAPER_LEVELS = {
    'BLOCK': 'BLOCK',
    'GRAMPANCHAYAT': 'PANCHAYAT',
    'DISTRICT': 'DISTRICT'
}

def get_financial_year():
    """
    Get the current financial year in YYYY-YYYY format
    
    Returns:
        str: Financial year in format YYYY-YYYY 
    """
    from datetime import datetime
    current_date = datetime.now()
    # If current month is January to March, use previous year as start
    if current_date.month <= 3:
        return f"{current_date.year-1}-{current_date.year}"
    # If current month is April to December, use current year as start
    return f"{current_date.year}-{current_date.year+1}"