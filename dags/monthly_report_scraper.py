from airflow.models import Variable
from datetime import datetime, timedelta
import json
from airflow import DAG
from airflow.operators.dummy import DummyOperator #type: ignore
from airflow.providers.postgres.operators.postgres import PostgresOperator #type: ignore
from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
from airflow.operators.python import PythonOperator #type: ignore
from airflow.operators.bash import BashOperator #type: ignore
from datetime import datetime, timedelta

# Default arguments for the DAG
default_args = {
    'owner': 'airflow',
    'depends_on_past': False,
    'email': ['bhanu.marwah@dhwaniris.com'],
    'email_on_failure': True,
    'email_on_retry': False,
    'retries': 2,
    'retry_delay': timedelta(minutes=5)
}

# Organize reports by schedule type
MONTHLY_REPORTS = [
    "Category Wise HouseholdWorkers",
    "Jobcard Not Issued",
    "Agewise Registered and Employed Persons",
    "Deleted Job Card/Applicants with AC No/Photos Uploaded",
    "Status of Mobile Number Registration of Workers",
    "Gender Wise Skilled-Semiskilled Registered worker",
    #"Approved Labour Budget Demand Month Wise And Persondays Generated",
    "Work Demand Pattern During the Financial year",
    #"Progress Report",
    "Employment Pattern During the year",
    "SC ST Employment Status",
    "Work Status",
    "No Of Works Under Convergence Entered in MIS-WORKs",
    "Amrit Sarovar Works Report",
    "Average Wage Paid Report",
    "NO of GP With Nil Expenditure",
    #"Chart of Work Demand Pattern",
    "JSA Category-wise Status Report",
    "JSA Nurseries and Plantation Report",
    "JSA Catch the Rain CTR Expenditure State-wise/Activity Category-wise Details",
    "Job Card Verification Report",
    "SECC Mapping Status Report",
    "SHG Agri-Nutrition garden With Area Covered",
    "No of PMAY-GIAY works completed in AwaasSoft but not yet completed in NREGASoft"
    
]


FINANCIAL_YEAR = "2024-2025"

def update_report_status(**context):
    """
    Update status to IN_PROGRESS for all reports in WEEKLY_REPORTS
    """
    from airflow.providers.postgres.hooks.postgres import PostgresHook # pyright: ignore[reportMissingImports]
    postgres_hook = PostgresHook(postgres_conn_id="mypostgres")
    conn = postgres_hook.get_conn()
    cursor = conn.cursor()
    
    updated_reports = []
    
    # First, verify if the records exist
    for report_name in MONTHLY_REPORTS:
        cursor.execute(
            """
            SELECT "Report_name" FROM nrega_report_records 
            WHERE "Report_name" = %s
            """, 
            (report_name,)
        )
        result = cursor.fetchone()
        if result is not None:
            # Update status to IN_PROGRESS
            cursor.execute(
                """
                UPDATE nrega_report_records 
                SET status = 'IN_PROGRESS'
                WHERE "Report_name" = %s
                RETURNING "Report_name"
                """, 
                (report_name,)
            )
            updated = cursor.fetchone()
            if updated:
                updated_reports.append(updated[0])
                print(f"Updated status for {report_name} to IN_PROGRESS")
        else:
            # Insert a new record
            try:
                cursor.execute(
                    """
                    INSERT INTO nrega_report_records ("Report_name", status)
                    VALUES (%s, 'IN_PROGRESS')
                    RETURNING "Report_name"
                    """,
                    (report_name,)
                )
                inserted = cursor.fetchone()
                if inserted:
                    updated_reports.append(inserted[0])
                    print(f"Inserted new record for {report_name} with status IN_PROGRESS")
            except Exception as e:
                print(f"Error inserting record for {report_name}: {e}")
    
    conn.commit()
    cursor.close()
    conn.close()
    
    # Push the list of updated reports to XCom for the next task
    context['ti'].xcom_push(key='updated_reports', value=updated_reports)
    
    return updated_reports

def run_main_script(**context):
    """
    Run processing functions directly from main.py with correct DB connection
    """
    import os
    import sys
    
    # Get the list of updated reports from XCom
    ti = context['ti']
    updated_reports = ti.xcom_pull(task_ids='update_report_status', key='updated_reports')
    
    print(f"Processing reports: {updated_reports}")
    
    try:
        # First, get the Postgres connection details from Airflow
        from airflow.providers.postgres.hooks.postgres import PostgresHook # pyright: ignore[reportMissingImports]
        postgres_hook = PostgresHook(postgres_conn_id="mypostgres")
        conn = postgres_hook.get_conn()
        db_params = {
            'host': conn.info.host,
            'port': conn.info.port,
            'dbname': conn.info.dbname,
            'user': conn.info.user,
            'password': conn.info.password
        }
        conn.close()
        
        print(f"Using database connection: {db_params['host']}:{db_params['port']}/{db_params['dbname']} as {db_params['user']}")
        
        # Add the dags directory to Python path
        sys.path.append("/opt/airflow/dags")
        
        # First, patch the Database class in main.py to use our connection
        import config
        config.DB_CONFIG.update({
            'host': db_params['host'],
            'port': db_params['port'],
            'dbname': db_params['dbname'],
            'user': db_params['user'],
            'password': db_params['password']
        })
        
        # Now import the functions from main.py
        from main import process_report
        
        # Process each report directly using details from our previous query
        for report_name in updated_reports:
            # Get report details directly from Airflow's database connection
            postgres_hook = PostgresHook(postgres_conn_id="mypostgres")
            conn = postgres_hook.get_conn()
            cursor = conn.cursor()
            
            cursor.execute("""
                SELECT
                    id,
                    "Report_name",
                    "Report_url",
                    "Level",
                    table_name,
                    "Schema", 
                    html_parser
                FROM nrega_report_records
                WHERE "Report_name" = %s
            """, (report_name,))
            
            row = cursor.fetchone()
            cursor.close()
            conn.close()
            
            if row:
                # Convert the row to a dictionary
                report = {
                    'id': row[0],
                    'Report_name': row[1],
                    'Report_url': row[2],
                    'Level': row[3],
                    'table_name': row[4],
                    'Schema': row[5],
                    'html_parser': row[6]
                }
                
                print(f"Processing report: {report_name}")
                success = process_report(report, FINANCIAL_YEAR)
                print(f"Process result: {'Success' if success else 'Failed'}")
            else:
                print(f"Report not found in database: {report_name}")
        
        # Update to COMPLETED status for all reports
        postgres_hook = PostgresHook(postgres_conn_id="mypostgres")
        conn = postgres_hook.get_conn()
        cursor = conn.cursor()
        
        for report_name in updated_reports:
            cursor.execute(
                """
                UPDATE nrega_report_records 
                SET status = 'COMPLETED'
                WHERE "Report_name" = %s
                """, 
                (report_name,)
            )
            print(f"Updated status for {report_name} to COMPLETED")
        
        conn.commit()
        cursor.close()
        conn.close()
        
    except Exception as e:
        print(f"Error processing reports: {e}")
        import traceback
        print(traceback.format_exc())
        
        try:
            # Update status to ERROR for each report
            postgres_hook = PostgresHook(postgres_conn_id="mypostgres")
            conn = postgres_hook.get_conn()
            cursor = conn.cursor()
            
            for name in updated_reports:
                cursor.execute(
                    """
                    UPDATE nrega_report_records 
                    SET status = 'ERROR'
                    WHERE "Report_name" = %s
                    """, 
                    (name,)
                )
                print(f"Updated status for {name} to ERROR")
            
            conn.commit()
            cursor.close()
            conn.close()
        except Exception as inner_e:
            print(f"Error updating report status: {inner_e}")
            print(traceback.format_exc())
        
        raise e
    
    return True

# Create DAG for weekly reports
with DAG(
    dag_id="nrega_monthly_reports",
    default_args=default_args,
    description='NREGA Monthly Reports Scraper for Multiple Years',
    schedule_interval='0 3 1 * *',  # Run at 3 AM on the 1st of each month
    start_date=datetime(2024, 1, 1),
    catchup=False,
    tags=['nrega', 'scraper', 'monthly', 'multi_year']
) as monthly_dag:
    
    start = DummyOperator(task_id="start")
    
    # Task 1: Update report status to IN_PROGRESS
    update_report_status_task = PythonOperator(
        task_id='update_report_status',
        python_callable=update_report_status,
        provide_context=True,
    )
    
    # Task 2: Run the main.py script
    run_main_script_task = PythonOperator(
        task_id='run_main_script',
        python_callable=run_main_script,
        provide_context=True,
    )
    
    end = DummyOperator(task_id="end")
    
    # Define the task dependencies
    start >> update_report_status_task >> run_main_script_task >> end

# Register the DAGs
globals()["nrega_monthly_reports"] = monthly_dag