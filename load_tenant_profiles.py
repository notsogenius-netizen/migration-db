#!/usr/bin/env python3
"""
CSV to PostgreSQL Tenant Profile Loader
Loads tenant profile data from CSV into cenomi.tenant_profiles table.
"""

import sys
import csv
import logging
import os
import re
from datetime import datetime
from typing import Dict, Optional, List, Tuple
import psycopg2
from psycopg2 import extras
from tqdm import tqdm
import argparse
from sshtunnel import SSHTunnelForwarder


# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('tenant_profile_loader.log'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)


class TenantProfileLoader:
    """Handles loading tenant profile data from CSV to PostgreSQL."""
    
    def __init__(self, db_url: str, csv_file: str, batch_size: int = 10000, use_tunnel: bool = False, insert_batch_size: int = 1000):
        """
        Initialize the loader.
        
        Args:
            db_url: PostgreSQL connection URL
            csv_file: Path to CSV file
            batch_size: Number of rows per commit (default: 10000)
            use_tunnel: Whether to use SSH tunnel for connection
            insert_batch_size: Number of rows per batch insert (default: 1000)
        """
        self.db_url = db_url
        self.use_tunnel = use_tunnel
        self.tunnel = None
        self.csv_file = csv_file
        self.batch_size = batch_size
        self.insert_batch_size = insert_batch_size
        self.conn = None
        self.cursor = None
        
        # Statistics
        self.stats = {
            'total_rows': 0,
            'successful_inserts': 0,
            'failed_rows': 0,
            'skipped_rows': 0,
            'parent_updates': 0
        }
        
        self.error_log = []
    
    def _setup_ssh_tunnel(self):
        """Setup SSH tunnel if required."""
        if not self.use_tunnel:
            return
        
        try:
            logger.info("Setting up SSH tunnel...")
            
            # Read SSH configuration from environment variables
            ssh_host = os.getenv('SSH_HOST')
            ssh_user = os.getenv('SSH_USER')
            ssh_key_file = os.getenv('SSH_KEY_FILE')
            ssh_port = int(os.getenv('SSH_PORT', '22'))
            db_host = os.getenv('DB_HOST')
            db_port = int(os.getenv('DB_PORT', '5432'))
            
            # Validate required parameters
            if not all([ssh_host, ssh_user, ssh_key_file, db_host]):
                missing = []
                if not ssh_host: missing.append('SSH_HOST')
                if not ssh_user: missing.append('SSH_USER')
                if not ssh_key_file: missing.append('SSH_KEY_FILE')
                if not db_host: missing.append('DB_HOST')
                raise ValueError(f"Missing required environment variables for SSH tunnel: {', '.join(missing)}")
            
            # Verify SSH key file exists
            if not os.path.exists(ssh_key_file):
                raise FileNotFoundError(f"SSH key file not found: {ssh_key_file}")
            
            logger.info(f"SSH tunnel: {ssh_user}@{ssh_host}:{ssh_port} -> {db_host}:{db_port}")
            
            # Create SSH tunnel
            self.tunnel = SSHTunnelForwarder(
                (ssh_host, ssh_port),
                ssh_username=ssh_user,
                ssh_pkey=ssh_key_file,
                remote_bind_address=(db_host, db_port),
                local_bind_address=('127.0.0.1', 0)
            )
            
            # Start the tunnel
            self.tunnel.start()
            logger.info(f"SSH tunnel established on local port {self.tunnel.local_bind_port}")
            
            # Modify database URL to use the tunnel
            url_pattern = r'postgresql://([^@]+@)?([^:/]+)(:\d+)?(/.*)?'
            match = re.match(url_pattern, self.db_url)
            
            if match:
                credentials = match.group(1) or ''
                path = match.group(4) or '/postgres'
                self.db_url = f'postgresql://{credentials}127.0.0.1:{self.tunnel.local_bind_port}{path}'
                logger.info(f"Modified DB URL to use tunnel: postgresql://{credentials}127.0.0.1:{self.tunnel.local_bind_port}{path}")
            else:
                logger.warning("Could not parse database URL, using tunnel port directly")
                self.db_url = f'postgresql://127.0.0.1:{self.tunnel.local_bind_port}/postgres'
                
        except Exception as e:
            logger.error(f"Failed to setup SSH tunnel: {e}")
            if self.tunnel:
                self.tunnel.stop()
            raise
    
    def connect(self):
        """Establish database connection."""
        try:
            self._setup_ssh_tunnel()
            logger.info("Connecting to database...")
            self.conn = psycopg2.connect(self.db_url)
            self.cursor = self.conn.cursor()
            logger.info("Database connection established")
        except Exception as e:
            logger.error(f"Failed to connect to database: {e}")
            raise
    
    def disconnect(self):
        """Close database connection and SSH tunnel."""
        if self.cursor:
            self.cursor.close()
        if self.conn:
            self.conn.close()
        logger.info("Database connection closed")
        
        if self.tunnel:
            try:
                self.tunnel.stop()
                logger.info("SSH tunnel closed")
            except Exception as e:
                logger.warning(f"Error closing SSH tunnel: {e}")
    
    def parse_date(self, date_str: str) -> Optional[datetime]:
        """
        Parse date string from CSV. Handles multiple date formats including ISO format with T.
        """
        if not date_str or date_str.strip() == '':
            return None
        
        date_str = date_str.strip()
        
        # Skip invalid date indicators
        if date_str in ['00:00.0', '0:00:00', '00:00:00']:
            return None
        
        # Try various date formats
        formats = [
            '%Y-%m-%dT%H:%M:%S.%f',    # 2006-01-02T15:04:05.999
            '%Y-%m-%dT%H:%M:%S',        # 2006-01-02T15:04:05
            '%Y-%m-%d %H:%M:%S.%f',     # 2017-04-19 19:01:31.123
            '%Y-%m-%d %H:%M:%S',        # 2017-04-19 19:01:31
            '%Y-%m-%d',                 # 2017-04-19
            '%m/%d/%Y %H:%M:%S',        # 04/19/2017 19:01:31
            '%m/%d/%Y',                 # 04/19/2017
            '%d/%m/%Y %H:%M:%S',        # 19/04/2017 19:01:31
            '%d/%m/%Y',                 # 19/04/2017
            '%Y/%m/%d %H:%M:%S',        # 2017/04/19 19:01:31
            '%Y/%m/%d',                 # 2017/04/19
        ]
        
        for fmt in formats:
            try:
                parsed_date = datetime.strptime(date_str, fmt)
                if parsed_date.year < 1900 or parsed_date.year > 2100:
                    logger.debug(f"Date out of reasonable range: {date_str}")
                    return None
                return parsed_date
            except ValueError:
                continue
        
        logger.debug(f"Could not parse date: {date_str}")
        return None
    
    def parse_float(self, value: str) -> Optional[float]:
        """Parse float value from CSV."""
        if not value or value.strip() == '':
            return None
        try:
            return float(value.strip())
        except:
            logger.debug(f"Could not parse float: {value}")
            return None
    
    def clean_customer_code(self, customer_code: str) -> str:
        """Remove blank spaces from customer_code."""
        if not customer_code:
            return ''
        return customer_code.replace(" ", "").strip()
    
    def transform_row(self, row: Dict) -> Optional[Dict]:
        """
        Transform a CSV row into database-ready format.
        Returns transformed data or None if skipped.
        """
        try:
            # Clean customer_code (remove spaces)
            customer_code_raw = row.get('Customer_Code', '').strip()
            customer_code = self.clean_customer_code(customer_code_raw)
            
            if not customer_code:
                logger.debug(f"Skipping row with empty customer_code")
                return None
            
            # Parse customer_id (float in CSV, convert to int if possible)
            customer_id_raw = row.get('Customer_ID', '')
            customer_id = None
            if customer_id_raw:
                customer_id_float = self.parse_float(customer_id_raw)
                if customer_id_float:
                    customer_id = int(customer_id_float)
            
            # Parse customer_parent_id (float in CSV, convert to int if possible)
            customer_parent_id_raw = row.get('Customer_Parent_ID', '')
            customer_parent_id = None
            if customer_parent_id_raw and customer_parent_id_raw.strip():
                customer_parent_id_float = self.parse_float(customer_parent_id_raw)
                if customer_parent_id_float:
                    customer_parent_id = int(customer_parent_id_float)
            
            # Parse dates
            create_date = self.parse_date(row.get('CreateDate', ''))
            last_modified_date = self.parse_date(row.get('LastModifiedDate', ''))
            
            # Build transformed row
            transformed = {
                'customer_id': customer_id,
                'customer_code': customer_code,
                'company_name': row.get('Company_Name_English', '').strip() or None,
                'company_name_ar': row.get('Company_Name_Arbaic', '').strip() or None,
                'company_city': row.get('Company_HQ_Region', '').strip() or None,
                'customer_parent_id': customer_parent_id,
                'pms_created_at': create_date,
                'pms_last_modified_at': last_modified_date,
                'tenant_profile_status': 'ACTIVE',
                'pms': 'YARDI',
                'created_at': datetime.now(),
                'updated_at': datetime.now()
            }
            
            return transformed
            
        except Exception as e:
            logger.error(f"Error transforming row: {e}")
            logger.debug(f"Problematic row: {row}")
            return None
    
    def batch_insert_upsert(self, rows_data: list) -> Tuple[int, int]:
        """
        Smart UPSERT logic:
        - If customer_code doesn't exist → INSERT new record
        - If customer_code exists → Only UPDATE if CSV pms_last_modified_at is newer
        - When updating, preserve: created_by, updated_by, parent_tenant_profile_id, created_at
        """
        if not rows_data:
            return 0, 0
        
        try:
            columns = [
                'customer_id', 'customer_code', 'company_name', 'company_name_ar',
                'company_city', 'customer_parent_id', 'pms_created_at',
                'pms_last_modified_at', 'tenant_profile_status', 'pms',
                'created_at', 'updated_at'
            ]
            
            values = [tuple(row[col] for col in columns) for row in rows_data]
            
            upsert_sql = """
                INSERT INTO cenomi.tenant_profiles (
                    customer_id, customer_code, company_name, company_name_ar,
                    company_city, customer_parent_id, pms_created_at,
                    pms_last_modified_at, tenant_profile_status, pms,
                    created_at, updated_at
                ) VALUES %s
                ON CONFLICT (customer_code) 
                DO UPDATE SET
                    customer_id = EXCLUDED.customer_id,
                    company_name = EXCLUDED.company_name,
                    company_name_ar = EXCLUDED.company_name_ar,
                    company_city = EXCLUDED.company_city,
                    customer_parent_id = EXCLUDED.customer_parent_id,
                    pms_created_at = EXCLUDED.pms_created_at,
                    pms_last_modified_at = EXCLUDED.pms_last_modified_at,
                    tenant_profile_status = EXCLUDED.tenant_profile_status,
                    pms = EXCLUDED.pms,
                    updated_at = NOW()
                WHERE EXCLUDED.pms_last_modified_at IS NOT NULL
                  AND (
                      EXCLUDED.pms_last_modified_at > cenomi.tenant_profiles.pms_last_modified_at
                      OR cenomi.tenant_profiles.pms_last_modified_at IS NULL
                  )
                  -- Note: Only updates if CSV has pms_last_modified_at and it's newer
                  -- Preserves: created_at, created_by, updated_by, parent_tenant_profile_id
            """
            
            extras.execute_values(self.cursor, upsert_sql, values, page_size=len(values))
            return len(rows_data), 0
            
        except Exception as e:
            logger.error(f"Batch upsert failed: {e}")
            return 0, len(rows_data)
    
    def update_parent_tenant_profile_ids(self):
        """
        PHASE 2: Update parent_tenant_profile_id relationships.
        Matches child's customer_parent_id to parent's customer_id to find parent's tenant_profile_id.
        """
        logger.info("Updating parent_tenant_profile_id relationships...")
        
        try:
            # Use efficient batch UPDATE query
            update_sql = """
                UPDATE cenomi.tenant_profiles AS child
                SET parent_tenant_profile_id = parent.tenant_profile_id
                FROM cenomi.tenant_profiles AS parent
                WHERE child.customer_parent_id = parent.customer_id
                  AND child.customer_parent_id IS NOT NULL
                  AND parent.customer_id IS NOT NULL
            """
            
            self.cursor.execute(update_sql)
            updated_count = self.cursor.rowcount
            self.stats['parent_updates'] = updated_count
            
            logger.info(f"Updated parent_tenant_profile_id for {updated_count:,} tenant profiles")
            
        except Exception as e:
            logger.error(f"Failed to update parent_tenant_profile_id: {e}")
            raise
    
    def load_data(self):
        """Main method to load data from CSV to database."""
        logger.info(f"Starting data load from {self.csv_file}")
        
        try:
            # Count total rows for progress bar
            with open(self.csv_file, 'r', encoding='utf-8') as f:
                total_rows = sum(1 for _ in f) - 1  # Subtract header
            
            logger.info(f"Total rows in file: {total_rows}")
            file_stats = {
                'total_rows': total_rows,
                'successful_inserts': 0,
                'failed_rows': 0,
                'skipped_rows': 0
            }
            
            # Read CSV file
            logger.info("Reading CSV file...")
            progress = tqdm(total=total_rows, desc="Loading tenant profiles", unit="rows")
            
            row_count = 0
            batch_buffer = []
            
            # Use utf-8-sig to handle BOM if present
            with open(self.csv_file, 'r', encoding='utf-8-sig') as f:
                reader = csv.DictReader(f)
                first_row = True
                
                for row in reader:
                    # Log first row keys to verify column names
                    if first_row:
                        logger.info(f"CSV columns found: {list(row.keys())}")
                        first_row = False
                    
                    row_count += 1
                    
                    try:
                        transformed = self.transform_row(row)
                        
                        if transformed is None:
                            file_stats['skipped_rows'] += 1
                            self.stats['skipped_rows'] += 1
                            progress.update(1)
                            continue
                        
                        batch_buffer.append(transformed)
                        
                        # Process batch when it reaches insert_batch_size
                        if len(batch_buffer) >= self.insert_batch_size:
                            successful, failed = self.batch_insert_upsert(batch_buffer)
                            
                            file_stats['successful_inserts'] += successful
                            self.stats['successful_inserts'] += successful
                            file_stats['failed_rows'] += failed
                            self.stats['failed_rows'] += failed
                            
                            batch_buffer = []
                        
                        # Log progress at batch_size boundaries (but don't commit - transaction handled in main)
                        if row_count % self.batch_size == 0:
                            if batch_buffer:
                                successful, failed = self.batch_insert_upsert(batch_buffer)
                                file_stats['successful_inserts'] += successful
                                self.stats['successful_inserts'] += successful
                                file_stats['failed_rows'] += failed
                                self.stats['failed_rows'] += failed
                                batch_buffer = []
                            
                            logger.info(f"Processed batch at row {row_count} (will commit at end)")
                        
                        progress.update(1)
                    
                    except Exception as e:
                        file_stats['failed_rows'] += 1
                        self.stats['failed_rows'] += 1
                        logger.error(f"Error processing row {row_count}: {e}")
                        self.error_log.append({
                            'file': self.csv_file,
                            'row_number': row_count,
                            'customer_code': row.get('Customer_Code'),
                            'error': str(e)
                        })
            
            # Insert any remaining rows in buffer
            if batch_buffer:
                successful, failed = self.batch_insert_upsert(batch_buffer)
                file_stats['successful_inserts'] += successful
                self.stats['successful_inserts'] += successful
                file_stats['failed_rows'] += failed
                self.stats['failed_rows'] += failed
            
            # Don't commit here - let main() handle transaction commit after Phase 2
            logger.info("Data load completed (will commit after Phase 2)")
            
            progress.close()
            
            # Update total stats
            self.stats['total_rows'] += file_stats['total_rows']
            
            # Log file summary
            logger.info("=" * 80)
            logger.info(f"FILE SUMMARY: {self.csv_file}")
            logger.info("=" * 80)
            logger.info(f"Rows in file:           {file_stats['total_rows']:,}")
            logger.info(f"Successful inserts:     {file_stats['successful_inserts']:,}")
            logger.info(f"Failed rows:            {file_stats['failed_rows']:,}")
            logger.info(f"Skipped rows:           {file_stats['skipped_rows']:,}")
            logger.info("=" * 80)
            
        except Exception as e:
            logger.error(f"Fatal error loading file {self.csv_file}: {e}")
            raise
    
    def print_summary(self):
        """Print summary statistics."""
        logger.info("=" * 80)
        logger.info("OVERALL LOAD SUMMARY")
        logger.info("=" * 80)
        logger.info(f"Total rows processed:   {self.stats['total_rows']:,}")
        logger.info(f"Successful inserts:     {self.stats['successful_inserts']:,}")
        logger.info(f"Failed rows:            {self.stats['failed_rows']:,}")
        logger.info(f"Skipped rows:           {self.stats['skipped_rows']:,}")
        logger.info(f"Parent relationships updated: {self.stats['parent_updates']:,}")
        logger.info("=" * 80)
        
        if self.stats['failed_rows'] > 0:
            logger.warning(f"Check tenant_profile_loader.log for details on failed rows")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description='Load tenant profile data from CSV to PostgreSQL'
    )
    parser.add_argument(
        '--db-url',
        required=True,
        help='PostgreSQL connection URL (e.g., postgresql://user:pass@host:port/dbname)'
    )
    parser.add_argument(
        '--csv-file',
        required=True,
        help='Path to CSV file'
    )
    parser.add_argument(
        '--batch-size',
        type=int,
        default=10000,
        help='Number of rows per commit (default: 10000)'
    )
    parser.add_argument(
        '--insert-batch-size',
        type=int,
        default=1000,
        help='Number of rows per batch insert (default: 1000)'
    )
    parser.add_argument(
        '--tunnel',
        action='store_true',
        help='Use SSH tunnel to connect to database (requires SSH_HOST, SSH_USER, SSH_KEY_FILE, DB_HOST environment variables)'
    )
    
    args = parser.parse_args()
    
    loader = TenantProfileLoader(
        db_url=args.db_url,
        csv_file=args.csv_file,
        batch_size=args.batch_size,
        use_tunnel=args.tunnel,
        insert_batch_size=args.insert_batch_size
    )
    
    try:
        loader.connect()
        
        # Start transaction
        loader.conn.autocommit = False
        
        try:
            # PHASE 1: Load tenant profiles
            logger.info("=" * 80)
            logger.info("PHASE 1: Loading Tenant Profiles")
            logger.info("=" * 80)
            loader.load_data()
            
            # PHASE 2: Update parent relationships
            logger.info("=" * 80)
            logger.info("PHASE 2: Updating Parent Tenant Profile IDs")
            logger.info("=" * 80)
            loader.update_parent_tenant_profile_ids()
            
            # Final commit
            logger.info("All operations completed successfully. Committing transaction...")
            loader.conn.commit()
            logger.info("✓ Transaction committed successfully")
            
            loader.print_summary()
            
        except Exception as e:
            # Rollback on any error
            logger.error(f"Error during load: {e}")
            logger.warning("Rolling back transaction - all changes will be undone")
            loader.conn.rollback()
            logger.info("✓ Transaction rolled back - original data preserved")
            raise
        
    except Exception as e:
        logger.error(f"Failed to complete data load: {e}")
        sys.exit(1)
    finally:
        loader.disconnect()
        
        # Write error log if there are errors
        if loader.error_log:
            with open('tenant_profile_loader_errors.log', 'w') as f:
                f.write("File,Row Number,Customer_Code,Error\n")
                for error in loader.error_log:
                    f.write(f"{error.get('file', 'unknown')},{error['row_number']},{error.get('customer_code', '')},{error['error']}\n")
            logger.info(f"Error log written to tenant_profile_loader_errors.log")


if __name__ == '__main__':
    main()

