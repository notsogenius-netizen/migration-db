#!/usr/bin/env python3
"""
CSV to PostgreSQL Amendments Loader
Loads amendment data from CSV into cenomi.leased_units_amendments table and updates leases.
"""

import sys
import csv
import logging
import os
import re
from datetime import datetime
from typing import Dict, Optional, Tuple, List
from decimal import Decimal
from collections import defaultdict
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
        logging.FileHandler('amendments_loader.log'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)


class AmendmentsLoader:
    """Handles loading amendment data from CSV to PostgreSQL."""
    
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
        
        # Lookup caches
        self.lease_cache: Dict[str, str] = {}  # pms_tenant_code -> lease_id
        
        # Statistics
        self.stats = {
            'total_rows': 0,
            'successful_inserts': 0,
            'failed_rows': 0,
            'skipped_rows': 0,
            'skipped_missing_lease': 0,
            'skipped_missing_amendment_id': 0,
            'inserted_without_amid': 0
        }
        
        self.error_log = []
        self.skipped_rows_data = []  # Store full skipped rows with reason
    
    def _setup_ssh_tunnel(self):
        """Setup SSH tunnel if required."""
        if not self.use_tunnel:
            return
        
        try:
            logger.info("Setting up SSH tunnel...")
            
            ssh_host = os.getenv('SSH_HOST')
            ssh_user = os.getenv('SSH_USER')
            ssh_key_file = os.getenv('SSH_KEY_FILE')
            ssh_port = int(os.getenv('SSH_PORT', '22'))
            db_host = os.getenv('DB_HOST')
            db_port = int(os.getenv('DB_PORT', '5432'))
            
            if not all([ssh_host, ssh_user, ssh_key_file, db_host]):
                missing = []
                if not ssh_host: missing.append('SSH_HOST')
                if not ssh_user: missing.append('SSH_USER')
                if not ssh_key_file: missing.append('SSH_KEY_FILE')
                if not db_host: missing.append('DB_HOST')
                raise ValueError(f"Missing required environment variables for SSH tunnel: {', '.join(missing)}")
            
            if not os.path.exists(ssh_key_file):
                raise FileNotFoundError(f"SSH key file not found: {ssh_key_file}")
            
            logger.info(f"SSH tunnel: {ssh_user}@{ssh_host}:{ssh_port} -> {db_host}:{db_port}")
            
            self.tunnel = SSHTunnelForwarder(
                (ssh_host, ssh_port),
                ssh_username=ssh_user,
                ssh_pkey=ssh_key_file,
                remote_bind_address=(db_host, db_port),
                local_bind_address=('127.0.0.1', 0)
            )
            
            self.tunnel.start()
            logger.info(f"SSH tunnel established on local port {self.tunnel.local_bind_port}")
            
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
    
    def truncate_table(self):
        """
        Truncate the cenomi.leased_units_amendments table.
        NOTE: Does NOT commit - must be called within a transaction.
        If the transaction fails, this will be rolled back automatically.
        """
        try:
            logger.warning("=" * 80)
            logger.warning("⚠️  TRUNCATING TABLE: cenomi.leased_units_amendments")
            logger.warning("⚠️  This will DELETE ALL existing amendment data!")
            logger.warning("⚠️  Transaction-based: Will rollback if load fails")
            logger.warning("=" * 80)
            
            self.cursor.execute("SELECT COUNT(*) FROM cenomi.leased_units_amendments")
            count_before = self.cursor.fetchone()[0]
            logger.info(f"Current record count: {count_before:,}")
            
            logger.info("Executing TRUNCATE TABLE (within transaction)...")
            self.cursor.execute("TRUNCATE TABLE cenomi.leased_units_amendments CASCADE")
            # NOTE: No commit here - will commit only if entire load succeeds
            
            self.cursor.execute("SELECT COUNT(*) FROM cenomi.leased_units_amendments")
            count_after = self.cursor.fetchone()[0]
            
            if count_after == 0:
                logger.info(f"✓ Table truncated (removed {count_before:,} records) - will commit only if load succeeds")
            else:
                logger.warning(f"⚠️  Truncate may not have completed: {count_after} records remain")
            
            logger.info("=" * 80)
            
        except Exception as e:
            logger.error(f"Failed to truncate table: {e}")
            raise
    
    def preload_lookups(self):
        """Preload lookup tables into memory for faster processing."""
        logger.info("Preloading lookup tables...")
        
        try:
            # Load leases
            logger.info("Loading leases...")
            self.cursor.execute("""
                SELECT pms_tenant_code, lease_id
                FROM cenomi.leases 
                WHERE pms_tenant_code IS NOT NULL
            """)
            for pms_tenant_code, lease_id in self.cursor.fetchall():
                self.lease_cache[pms_tenant_code.strip()] = lease_id
            logger.info(f"Loaded {len(self.lease_cache)} leases")
            
        except Exception as e:
            logger.error(f"Failed to preload lookups: {e}")
            raise
    
    def parse_date(self, date_str: str) -> Optional[datetime]:
        """Parse date string from CSV."""
        if not date_str or date_str.strip() == '':
            return None
        
        date_str = date_str.strip()
        
        if date_str in ['00:00.0', '0:00:00', '00:00:00']:
            return None
        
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
    
    def parse_decimal(self, value: str) -> Optional[Decimal]:
        """Parse decimal value from CSV."""
        if not value or value.strip() == '':
            return None
        try:
            return Decimal(value.strip())
        except:
            logger.debug(f"Could not parse decimal: {value}")
            return None
    
    def parse_int(self, value: str) -> Optional[int]:
        """Parse integer value from CSV."""
        if not value or value.strip() == '':
            return None
        try:
            return int(value.strip())
        except:
            logger.debug(f"Could not parse integer: {value}")
            return None
    
    def deduplicate_amendments(self, rows: List[Dict]) -> List[Dict]:
        """
        Deduplicate amendments by AMID (or Amendment_ID as fallback), concatenate Unit_Code values if multiple rows.
        """
        grouped = defaultdict(list)
        
        for row in rows:
            # Use AMID first, then fallback to Amendment_ID
            amendment_id = row.get('AMID', '').strip() or row.get('Amendment_ID', '').strip()
            if amendment_id:
                grouped[amendment_id].append(row)
            else:
                # If no AMID, treat each row as unique (will create new records)
                grouped[f"__no_amid_{len(grouped)}"].append(row)
        
        deduplicated = []
        for amendment_id, group_rows in grouped.items():
            if len(group_rows) == 1:
                deduplicated.append(group_rows[0])
            else:
                # Multiple rows with same AMID - concatenate Unit_Code
                base_row = group_rows[0].copy()
                unit_codes = []
                for row in group_rows:
                    unit_code = row.get('Unit_Code', '').strip()
                    if unit_code:
                        unit_codes.append(unit_code)
                
                if unit_codes:
                    base_row['Unit_Code'] = ','.join(unit_codes)
                
                deduplicated.append(base_row)
        
        logger.info(f"Deduplicated {len(rows)} rows to {len(deduplicated)} unique amendments")
        return deduplicated
    
    def transform_row(self, row: Dict) -> Tuple[Optional[Dict], Optional[str]]:
        """Transform a CSV row into database-ready format."""
        try:
            tenant_code = row.get('Tenant_Code', '').strip()
            # Use AMID instead of Amendment_ID
            amid = row.get('AMID', '').strip() or row.get('Amendment_ID', '').strip()
            
            # Lookup lease
            lease_id = self.lease_cache.get(tenant_code)
            if not lease_id:
                logger.debug(f"Missing lease for Tenant_Code: {tenant_code}")
                self.stats['skipped_missing_lease'] += 1
                return (None, 'Missing lease')
            
            # Parse AMID - if not present, we'll still create a new record (pms_amendment_id will be NULL)
            pms_amendment_id = self.parse_int(amid) if amid else None
            if not pms_amendment_id:
                self.stats['inserted_without_amid'] = self.stats.get('inserted_without_amid', 0) + 1
            
            # Parse dates
            amendment_start = self.parse_date(row.get('Amendment_Start', ''))
            amendment_end = self.parse_date(row.get('Amendment_End', ''))
            
            # Parse CreatedDate and LastModifiedDate from CSV
            pms_created_at = self.parse_date(
                row.get('CreatedDate', '') or 
                row.get('created_date', '') or
                row.get('Created_Date', '')
            )
            pms_last_modified_at = self.parse_date(
                row.get('LastModifiedDate', '') or 
                row.get('last_modified_date', '') or
                row.get('Last_Modified_Date', '')
            )
            
            # Use CreatedDate for created_at, LastModifiedDate for updated_at
            # Fallback to current timestamp if dates are not available
            created_at = pms_created_at if pms_created_at else datetime.now()
            updated_at = pms_last_modified_at if pms_last_modified_at else datetime.now()
            
            # Parse unit_code - convert to array if multiple values (comma-separated)
            unit_code_str = row.get('Unit_Code', '').strip()
            unit_code = None
            if unit_code_str:
                # Split by comma and create array
                unit_codes = [uc.strip() for uc in unit_code_str.split(',') if uc.strip()]
                if unit_codes:
                    unit_code = unit_codes
            
            # Parse other fields - only include columns that exist in the table
            transformed = {
                'lease_id': lease_id,
                'pms_amendment_id': pms_amendment_id,  # Can be NULL if AMID not present
                'unit_code': unit_code,  # ARRAY type
                'amendment_start': amendment_start,
                'amendment_end': amendment_end,
                'amendment_status': row.get('Amendment_Status', '').strip() or None,
                'amendment_type': row.get('Amendment_Type', '').strip() or None,
                'term': self.parse_int(row.get('Term', '')),
                'description': row.get('Description', '').strip() or None,
                'holdover_amendment_id': self.parse_int(row.get('Holdover_Amendment_ID', '')),
                'holdover_start_date': self.parse_date(row.get('Holdover_Start_Date', '')),
                'holdover_end_date': self.parse_date(row.get('Holdover_End_Date', '')),
                'holdover_term': self.parse_int(row.get('Holdover_Term', '')),
                'rent_per_month': self.parse_decimal(row.get('Rent_Per_Month', '')),
                'rent_per_year': self.parse_decimal(row.get('Rent_Per_Year', '')),
                'gross_rent_per_month': self.parse_decimal(row.get('Gross_Rent_Per_Month', '')),
                'pms_created_at': pms_created_at,
                'pms_last_modified_at': pms_last_modified_at,
                'created_at': created_at,  # Use CreatedDate from CSV
                'updated_at': updated_at   # Use LastModifiedDate from CSV
            }
            
            return (transformed, None)  # Return tuple: (result, skip_reason)
            
        except Exception as e:
            logger.error(f"Error transforming row: {e}")
            logger.debug(f"Problematic row: {row}")
            return (None, f'Error: {str(e)}')
    
    def batch_insert_upsert(self, rows_data: list) -> Tuple[int, int]:
        """Batch insert rows with UPSERT logic."""
        if not rows_data:
            return 0, 0
        
        try:
            columns = [
                'lease_id', 'pms_amendment_id', 'unit_code',
                'amendment_start', 'amendment_end',
                'amendment_status', 'amendment_type',
                'term', 'description',
                'holdover_amendment_id', 'holdover_start_date',
                'holdover_end_date', 'holdover_term',
                'rent_per_month', 'rent_per_year', 'gross_rent_per_month',
                'pms_created_at', 'pms_last_modified_at',
                'created_at', 'updated_at'
            ]
            
            # Build values, handling array for unit_code
            values = []
            for row in rows_data:
                row_values = []
                for col in columns:
                    if col == 'unit_code' and row[col] is not None:
                        # Convert list to PostgreSQL array format
                        row_values.append(row[col])
                    else:
                        row_values.append(row[col])
                values.append(tuple(row_values))
            
            # UPSERT with date comparison - only update if CSV LastModifiedDate is newer
            # Logic:
            # 1. If pms_amendment_id (AMID) is NULL → Always INSERT (no conflict, creates new record)
            # 2. If pms_amendment_id exists in DB → Check date comparison:
            #    - If CSV.LastModifiedDate > DB.pms_last_modified_at → UPDATE (except lease_id, created_at)
            #    - If CSV.LastModifiedDate <= DB.pms_last_modified_at → SKIP (keep existing data)
            # 3. lease_id is NEVER updated (preserves foreign key relationship)
            upsert_sql = """
                INSERT INTO cenomi.leased_units_amendments (
                    lease_id, pms_amendment_id, unit_code,
                    amendment_start, amendment_end,
                    amendment_status, amendment_type,
                    term, description,
                    holdover_amendment_id, holdover_start_date,
                    holdover_end_date, holdover_term,
                    rent_per_month, rent_per_year, gross_rent_per_month,
                    pms_created_at, pms_last_modified_at,
                    created_at, updated_at
                ) VALUES %s
                ON CONFLICT (pms_amendment_id) 
                DO UPDATE SET
                    unit_code = EXCLUDED.unit_code,
                    amendment_start = EXCLUDED.amendment_start,
                    amendment_end = EXCLUDED.amendment_end,
                    amendment_status = EXCLUDED.amendment_status,
                    amendment_type = EXCLUDED.amendment_type,
                    term = EXCLUDED.term,
                    description = EXCLUDED.description,
                    holdover_amendment_id = EXCLUDED.holdover_amendment_id,
                    holdover_start_date = EXCLUDED.holdover_start_date,
                    holdover_end_date = EXCLUDED.holdover_end_date,
                    holdover_term = EXCLUDED.holdover_term,
                    rent_per_month = EXCLUDED.rent_per_month,
                    rent_per_year = EXCLUDED.rent_per_year,
                    gross_rent_per_month = EXCLUDED.gross_rent_per_month,
                    pms_created_at = EXCLUDED.pms_created_at,
                    pms_last_modified_at = EXCLUDED.pms_last_modified_at,
                    updated_at = EXCLUDED.updated_at
                    -- Note: lease_id is NOT updated (preserves foreign key)
                    -- Note: created_at is NOT updated (preserves original creation time)
                WHERE EXCLUDED.pms_last_modified_at IS NOT NULL
                  AND (
                      EXCLUDED.pms_last_modified_at > cenomi.leased_units_amendments.pms_last_modified_at
                      OR cenomi.leased_units_amendments.pms_last_modified_at IS NULL
                  )
                  -- Only update if CSV LastModifiedDate is newer than DB pms_last_modified_at
            """
            
            extras.execute_values(self.cursor, upsert_sql, values, page_size=len(values))
            return len(rows_data), 0
            
        except Exception as e:
            logger.error(f"Batch upsert failed: {e}")
            return 0, len(rows_data)
    
    def update_leases_with_latest_amendment(self):
        """Update leases with latest amendment information."""
        logger.info("Updating leases with latest amendment info...")
        
        try:
            update_sql = """
                WITH latest_amendments AS (
                    SELECT
                        lua.lease_id,
                        lua.holdover_amendment_id,
                        lua.holdover_start_date,
                        lua.holdover_end_date,
                        lua.holdover_term,
                        lua.rent_per_month,
                        lua.rent_per_year,
                        lua.gross_rent_per_month,
                        (lua.amendment_type || ' ' || lua.amendment_status) AS latest_amendment_status,
                        lua.amendment_start,
                        lua.amendment_end,
                        ROW_NUMBER() OVER (
                            PARTITION BY lua.lease_id 
                            ORDER BY lua.amendment_start DESC, lua.pms_amendment_id DESC
                        ) AS rn
                    FROM cenomi.leased_units_amendments lua
                )
                UPDATE cenomi.leases AS l
                SET
                    latest_amendment = la.amendment_start,
                    latest_amendment_status = la.latest_amendment_status,
                    holdover_amendment_id = la.holdover_amendment_id,
                    holdover_start_date = la.holdover_start_date,
                    holdover_end_date = la.holdover_end_date,
                    holdover_term = la.holdover_term,
                    rent_per_month = CASE 
                        WHEN la.rent_per_month IS NOT NULL AND la.rent_per_month != 0 
                        THEN la.rent_per_month 
                        ELSE l.rent_per_month 
                    END,
                    rent_per_year = CASE 
                        WHEN la.rent_per_year IS NOT NULL AND la.rent_per_year != 0 
                        THEN la.rent_per_year 
                        ELSE l.rent_per_year 
                    END,
                    gross_rent_per_month = CASE 
                        WHEN la.gross_rent_per_month IS NOT NULL AND la.gross_rent_per_month != 0 
                        THEN la.gross_rent_per_month 
                        ELSE l.gross_rent_per_month 
                    END,
                    end_date = CASE 
                        WHEN la.amendment_end IS NOT NULL
                            AND la.amendment_end::text != ''
                            AND la.amendment_end > l.end_date
                        THEN la.amendment_end
                        ELSE l.end_date
                    END
                FROM latest_amendments la
                WHERE l.lease_id = la.lease_id
                AND la.rn = 1
            """
            
            self.cursor.execute(update_sql)
            updated_count = self.cursor.rowcount
            # Don't commit here if in transaction mode - will commit at end
            if self.conn.autocommit:
                self.conn.commit()
            logger.info(f"Updated {updated_count} leases with latest amendment info")
            
        except Exception as e:
            logger.error(f"Failed to update leases with latest amendment: {e}")
            self.conn.rollback()
            raise
    
    def load_data(self):
        """Main method to load data from CSV to database."""
        logger.info(f"Starting data load from {self.csv_file}")
        
        try:
            # Count total rows for progress bar
            with open(self.csv_file, 'r', encoding='utf-8') as f:
                total_rows = sum(1 for _ in f) - 1
            
            logger.info(f"Total rows in file: {total_rows}")
            file_stats = {
                'total_rows': total_rows,
                'successful_inserts': 0,
                'failed_rows': 0,
                'skipped_rows': 0
            }
            
            # Read all rows first for deduplication
            logger.info("Reading CSV file...")
            all_rows = []
            # Use utf-8-sig to handle BOM if present
            with open(self.csv_file, 'r', encoding='utf-8-sig') as f:
                reader = csv.DictReader(f)
                first_row = True
                for row in reader:
                    # Log first row keys to verify column names
                    if first_row:
                        logger.info(f"CSV columns found: {list(row.keys())[:10]}... (showing first 10)")
                        first_row = False
                    all_rows.append(row)
            
            # Deduplicate
            logger.info("Deduplicating amendments...")
            deduplicated_rows = self.deduplicate_amendments(all_rows)
            
            # Process amendments
            progress = tqdm(total=len(deduplicated_rows), desc="Loading amendments", unit="rows")
            
            row_count = 0
            batch_buffer = []
            
            for row in deduplicated_rows:
                row_count += 1
                
                try:
                    result = self.transform_row(row)
                    
                    # Handle tuple return: (transformed_data, skip_reason)
                    if isinstance(result, tuple):
                        transformed, skip_reason = result
                    else:
                        # Backward compatibility: if not tuple, treat as old format
                        transformed = result
                        skip_reason = None
                    
                    if transformed is None:
                        # Row was skipped - store it with skip reason
                        skip_reason = skip_reason or 'Unknown reason'
                        self.skipped_rows_data.append({
                            'row': row,
                            'skip_reason': skip_reason
                        })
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
                    
                    # Note: We don't commit at batch boundaries when using truncate
                    # Everything is in one transaction that commits at the end
                    # This ensures rollback safety
                    if row_count % self.batch_size == 0:
                        if batch_buffer:
                            successful, failed = self.batch_insert_upsert(batch_buffer)
                            file_stats['successful_inserts'] += successful
                            self.stats['successful_inserts'] += successful
                            file_stats['failed_rows'] += failed
                            self.stats['failed_rows'] += failed
                            batch_buffer = []
                        
                        # Only commit if not in transaction mode (when truncate is used)
                        if self.conn.autocommit:
                            try:
                                self.conn.commit()
                                logger.info(f"Committed batch at row {row_count}")
                            except Exception as e:
                                logger.error(f"Failed to commit batch: {e}")
                                self.conn.rollback()
                    
                    progress.update(1)
                
                except Exception as e:
                    file_stats['failed_rows'] += 1
                    self.stats['failed_rows'] += 1
                    logger.error(f"Error processing row {row_count}: {e}")
                    self.error_log.append({
                        'file': self.csv_file,
                        'row_number': row_count,
                        'amendment_id': row.get('AMID') or row.get('Amendment_ID'),
                        'error': str(e)
                    })
            
            # Insert any remaining rows in buffer
            if batch_buffer:
                successful, failed = self.batch_insert_upsert(batch_buffer)
                file_stats['successful_inserts'] += successful
                self.stats['successful_inserts'] += successful
                file_stats['failed_rows'] += failed
                self.stats['failed_rows'] += failed
            
            # Final commit (only if not in transaction mode)
            if self.conn.autocommit:
                try:
                    self.conn.commit()
                    logger.info("Final commit completed")
                except Exception as e:
                    logger.error(f"Failed final commit: {e}")
                    self.conn.rollback()
            
            progress.close()
            
            # Update leases with latest amendment info
            logger.info("Updating leases with latest amendment information...")
            self.update_leases_with_latest_amendment()
            
            # Commit the update if in transaction mode
            if not self.conn.autocommit:
                logger.info("Data load completed (will commit after post-processing)")
            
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
            if file_stats['skipped_rows'] > 0:
                logger.info(f"  - Missing lease:          {self.stats['skipped_missing_lease']:,}")
                logger.info(f"  - Missing AMID:            {self.stats['skipped_missing_amendment_id']:,}")
            if self.stats.get('inserted_without_amid', 0) > 0:
                logger.info(f"  - Inserted without AMID:   {self.stats['inserted_without_amid']:,}")
            logger.info("=" * 80)
            
            # Write skipped rows to CSV file
            if self.skipped_rows_data:
                self.write_skipped_rows_csv()
            
        except Exception as e:
            logger.error(f"Fatal error loading file {self.csv_file}: {e}")
            raise
    
    def write_skipped_rows_csv(self):
        """Write all skipped rows to a CSV file with skip reason."""
        if not self.skipped_rows_data:
            return
        
        # Generate output filename based on input filename
        base_name = os.path.splitext(os.path.basename(self.csv_file))[0]
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        output_file = f"{base_name}_skipped_{timestamp}.csv"
        
        try:
            # Get all column names from the first skipped row
            if self.skipped_rows_data:
                first_row = self.skipped_rows_data[0]['row']
                fieldnames = list(first_row.keys())
                # Add skip_reason as the last column
                fieldnames.append('Skip_Reason')
                
                with open(output_file, 'w', newline='', encoding='utf-8') as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    writer.writeheader()
                    
                    for skipped_item in self.skipped_rows_data:
                        row_data = skipped_item['row'].copy()
                        row_data['Skip_Reason'] = skipped_item['skip_reason']
                        writer.writerow(row_data)
                
                logger.info(f"✓ Wrote {len(self.skipped_rows_data):,} skipped rows to: {output_file}")
            else:
                logger.info("No skipped rows to write")
                
        except Exception as e:
            logger.error(f"Failed to write skipped rows CSV: {e}")
            # Don't raise - this is not critical
    
    def print_summary(self):
        """Print summary statistics."""
        logger.info("=" * 80)
        logger.info("OVERALL LOAD SUMMARY")
        logger.info("=" * 80)
        logger.info(f"Total rows processed:   {self.stats['total_rows']:,}")
        logger.info(f"Successful inserts:     {self.stats['successful_inserts']:,}")
        logger.info(f"Failed rows:            {self.stats['failed_rows']:,}")
        logger.info(f"Skipped rows:           {self.stats['skipped_rows']:,}")
        if self.stats['skipped_rows'] > 0:
            logger.info(f"  - Missing lease:          {self.stats['skipped_missing_lease']:,}")
            logger.info(f"  - Missing AMID:            {self.stats['skipped_missing_amendment_id']:,}")
        if self.stats.get('inserted_without_amid', 0) > 0:
            logger.info(f"  - Inserted without AMID:   {self.stats['inserted_without_amid']:,}")
        logger.info("=" * 80)
        
        if self.stats['failed_rows'] > 0:
            logger.warning(f"Check amendments_loader_errors.log for details on failed rows")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description='Load amendment data from CSV to PostgreSQL'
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
        '--truncate',
        action='store_true',
        help='TRUNCATE the leased_units_amendments table before loading (WARNING: deletes all existing data)'
    )
    parser.add_argument(
        '--tunnel',
        action='store_true',
        help='Use SSH tunnel to connect to database (requires SSH_HOST, SSH_USER, SSH_KEY_FILE, DB_HOST environment variables)'
    )
    
    args = parser.parse_args()
    
    loader = AmendmentsLoader(
        db_url=args.db_url,
        csv_file=args.csv_file,
        batch_size=args.batch_size,
        use_tunnel=args.tunnel,
        insert_batch_size=args.insert_batch_size
    )
    
    try:
        loader.connect()
        
        # Start a transaction for safety (especially important with truncate)
        logger.info("Starting transaction...")
        loader.conn.autocommit = False
        
        try:
            if args.truncate:
                loader.truncate_table()
            
            loader.preload_lookups()
            loader.load_data()
            
            # Final commit - only if everything succeeded
            logger.info("All operations completed successfully. Committing transaction...")
            loader.conn.commit()
            logger.info("✓ Transaction committed successfully")
            
            loader.print_summary()
            
        except Exception as e:
            # Rollback on any error - this will undo truncate if it happened
            logger.error(f"Error during load: {e}")
            logger.warning("Rolling back transaction - all changes will be undone (including truncate)")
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
            with open('amendments_loader_errors.log', 'w') as f:
                f.write("File,Row Number,Amendment_ID,Error\n")
                for error in loader.error_log:
                    f.write(f"{error.get('file', 'unknown')},{error['row_number']},{error.get('amendment_id', '')},{error['error']}\n")
            logger.info(f"Error log written to amendments_loader_errors.log")


if __name__ == '__main__':
    main()

