import psycopg2
from psycopg2.extras import DictCursor, execute_values
import logging
from typing import List, Dict, Any, Optional, Union, Tuple
import json
from contextlib import contextmanager
from config import DB_CONFIG, LOGGING_CONFIG

logger = logging.getLogger(__name__)

class Database:
    def __init__(self, db_config: Dict[str, Any] = None):
        """Initialize database connection"""
        self.db_config = db_config or DB_CONFIG
        self.connection = None
        self.logger = logging.getLogger(__name__)

    @contextmanager
    def get_cursor(self, cursor_factory=DictCursor):
        """Context manager for database cursor"""
        if not self.connection or self.connection.closed:
            self.connect()
            
        cursor = None
        try:
            cursor = self.connection.cursor(cursor_factory=cursor_factory)
            yield cursor
            self.connection.commit()
        except Exception as e:
            self.connection.rollback()
            self.logger.error(f"Database error: {str(e)}")
            raise
        finally:
            if cursor:
                cursor.close()

    def connect(self) -> bool:
        """Establish database connection"""
        try:
            if not self.connection or self.connection.closed:
                self.connection = psycopg2.connect(
                    host=self.db_config['host'],
                    port=self.db_config['port'],
                    database=self.db_config['database'],
                    user=self.db_config['user'],
                    password=self.db_config['password']
                )
                self.logger.info("Successfully connected to PostgreSQL database")
            return True
        except Exception as e:
            self.logger.error(f"Database connection error: {str(e)}")
            return False

    def get_reports(self) -> List[Dict[str, Any]]:
        """Retrieve all reports from master table"""
        if not self.connect():
            return []

        try:
            with self.connection.cursor(cursor_factory=DictCursor) as cursor:
                cursor.execute("""
                    SELECT * FROM nrega_report_records 
                    ORDER BY id ASC
                """)
                
                reports = cursor.fetchall()
                self.logger.info(f"Found {len(reports)} reports")
                
                # Convert row objects to dictionaries and parse JSON fields
                report_list = []
                for report in reports:
                    report_dict = dict(report)
                    
                    # Parse scraper_config JSON
                    try:
                        if isinstance(report_dict.get('scraper_config'), str):
                            report_dict['scraper_config'] = json.loads(report_dict['scraper_config'])
                    except json.JSONDecodeError as e:
                        self.logger.error(f"Failed to parse configuration JSON for report {report_dict['id']}: {e}")
                        continue
                    
                    # Parse schema JSON if exists
                    try:
                        if isinstance(report_dict.get('Schema'), str):
                            report_dict['Schema'] = json.loads(report_dict['Schema'])
                    except json.JSONDecodeError as e:
                        self.logger.error(f"Failed to parse schema JSON for report {report_dict['id']}: {e}")
                        continue
                    
                    report_list.append(report_dict)
                
                return report_list

        except Exception as e:
            self.logger.error(f"Error fetching reports: {e}", exc_info=True)
            return []

    def create_table_from_schema(self, report: Dict[str, Any]) -> bool:
        """Create table using schema from report configuration stored in nrega_report_records"""
        if not self.connect():
            return False

        try:
            report_id = report.get('id')
            
            # Fetch schema from nrega_report_records table
            with self.connection.cursor() as cursor:
                cursor.execute('SELECT "Schema" FROM nrega_report_records WHERE id = %s', (report_id,))
                result = cursor.fetchone()
                if not result or not result[0]:
                    self.logger.error(f"No schema found for report_id {report_id}")
                    return False
                
                # Execute the CREATE TABLE statement directly
                create_query = result[0]
                cursor.execute(create_query)
                self.connection.commit()
                self.logger.info(f"Successfully created/verified table from schema")
                return True

        except Exception as e:
            self.logger.error(f"Error creating table: {e}", exc_info=True)
            self.connection.rollback()
            return False

    def insert_data(self, table_name: str, data: List[Dict[str, Any]]) -> bool:
        """Insert scraped data into specified table"""
        if not data:
            self.logger.warning("No data to insert")
            return False

        if not self.connect():
            return False

        try:
            with self.connection.cursor() as cursor:
                # Get columns from first row, dropping auto-generated columns:
                # - 'id': SERIAL/BIGSERIAL primary key — letting the DB auto-assign
                #   avoids duplicate key errors when the same id already exists from
                #   a previous run.
                import datetime as _dt
                now = _dt.datetime.now()

                columns = [c for c in data[0].keys() if c != 'id']

                # Inject created_at so each daily run's rows are distinct
                # from previous runs even if all other columns are identical.
                if 'created_at' not in columns:
                    columns.append('created_at')
                    for row in data:
                        row['created_at'] = now

                # Prepare the insert query (plain insert — no ON CONFLICT, so
                # every row lands; daily uniqueness is provided by created_at)
                columns_str = ','.join(f'"{col}"' for col in columns)
                query = f"""
                    INSERT INTO {table_name} ({columns_str})
                    VALUES %s
                """

                # Prepare values maintaining column order
                values = [[row.get(col) for col in columns] for row in data]

                # Execute batch insert
                execute_values(cursor, query, values)

                # cursor.rowcount is the ACTUAL number of rows inserted,
                # not just len(data) which ignores ON CONFLICT skips.
                actual_inserted = cursor.rowcount
                self.connection.commit()

                self.logger.info(
                    f"Successfully inserted {actual_inserted} of {len(data)} "
                    f"records into {table_name}"
                )
                if actual_inserted == 0:
                    self.logger.warning(
                        f"Zero rows committed to {table_name} — "
                        f"check for unique constraint conflicts or schema mismatch"
                    )
                    return False
                return True

        except Exception as e:
            self.logger.error(f"Error inserting data: {e}", exc_info=True)
            self.connection.rollback()
            return False

    def update_report_status(self, report_id: int, status: str, error_message: Optional[str] = None) -> bool:
        """Update report status and error message"""
        if not self.connect():
            return False

        try:
            with self.connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE nrega_report_records
                    SET status = %s,
                        error_message = %s,
                        last_run_at = NOW(),
                        updated_at = NOW()
                    WHERE id = %s
                """, (status, error_message, report_id))
                self.connection.commit()
                self.logger.info(f"Updated report {report_id} status to {status}")
                return True

        except Exception as e:
            self.logger.error(f"Error updating report status: {e}")
            self.connection.rollback()
            return False

    def close(self):
        """Close database connection"""
        if self.connection:
            self.connection.close()
            self.logger.info("Database connection closed")

    def get_report_level(self, report_id: int) -> str:
        """
        Get the level for a report from nrega_report_records table
        
        Args:
            report_id: The ID of the report
            
        Returns:
            str: The level in uppercase, or empty string if not found
        """
        if not self.connect():
            return ''

        try:
            with self.connection.cursor() as cursor:
                cursor.execute('SELECT "Level" FROM nrega_report_records WHERE id = %s', (report_id,))
                result = cursor.fetchone()
                return result[0].upper() if result else ''
        except Exception as e:
            self.logger.error(f"Error fetching report level: {e}")
            return ''

    def fetch_all(self, query: str, params: tuple = None) -> List[Dict[str, Any]]:
        """Execute query and fetch all results as dictionaries"""
        if not self.connect():
            return []

        try:
            with self.connection.cursor(cursor_factory=DictCursor) as cursor:
                cursor.execute(query, params)
                results = cursor.fetchall()
                return [dict(row) for row in results]
        except Exception as e:
            self.logger.error(f"Error executing fetch_all query: {e}")
            return []

    def fetch_one(self, query: str, params: tuple = None) -> Optional[Dict[str, Any]]:
        """Execute query and fetch one result as dictionary"""
        if not self.connect():
            return None

        try:
            with self.connection.cursor(cursor_factory=DictCursor) as cursor:
                cursor.execute(query, params)
                result = cursor.fetchone()
                return dict(result) if result else None
        except Exception as e:
            self.logger.error(f"Error executing fetch_one query: {e}")
            return None

    def execute_query(self, query: str, params: tuple = None) -> bool:
        """Execute a query without returning results"""
        if not self.connect():
            return False

        try:
            with self.connection.cursor() as cursor:
                cursor.execute(query, params)
                self.connection.commit()
                return True
        except Exception as e:
            self.logger.error(f"Error executing query: {e}")
            self.connection.rollback()
            return False

    def execute_many(self, query: str, params_list: List[tuple]) -> bool:
        """Execute many queries with different parameters"""
        if not self.connect():
            return False

        try:
            with self.connection.cursor() as cursor:
                cursor.executemany(query, params_list)
                self.connection.commit()
                return True
        except Exception as e:
            self.logger.error(f"Error executing many queries: {e}")
            self.connection.rollback()
            return False