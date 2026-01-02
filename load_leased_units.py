#!/usr/bin/env python3
"""
CSV to PostgreSQL Leased Units Loader
Loads leased units data from CSV into cenomi.leased_units table.
"""

import sys
import csv
import logging
import os
import re
from datetime import datetime
from typing import Dict, Optional, Tuple, List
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
        logging.FileHandler('leased_units_loader.log'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)


class LeasedUnitsLoader:
    """Handles loading leased units data from CSV to PostgreSQL."""
    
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
        self.lease_cache: Dict[str, Dict] = {}  # pms_tenant_code -> {lease_id, contract_status}
        self.unit_cache: Dict[int, Dict] = {}  # pms_unit_id -> {unit_id, unit_type, pms_unit_code}
        self.property_cache: Dict[str, str] = {}  # pms_property_code -> property_id
        
        # Statistics
        self.stats = {
            'total_rows': 0,
            'successful_inserts': 0,
            'failed_rows': 0,
            'skipped_rows': 0,
            'skipped_missing_lease': 0,
            'skipped_non_activated': 0,
            'skipped_missing_unit': 0,
            'skipped_missing_unit_id': 0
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
        Truncate the cenomi.leased_units table.
        NOTE: Does NOT commit - must be called within a transaction.
        If the transaction fails, this will be rolled back automatically.
        """
        try:
            logger.warning("=" * 80)
            logger.warning("⚠️  TRUNCATING TABLE: cenomi.leased_units")
            logger.warning("⚠️  This will DELETE ALL existing leased units data!")
            logger.warning("⚠️  Transaction-based: Will rollback if load fails")
            logger.warning("=" * 80)
            
            self.cursor.execute("SELECT COUNT(*) FROM cenomi.leased_units")
            count_before = self.cursor.fetchone()[0]
            logger.info(f"Current record count: {count_before:,}")
            
            logger.info("Executing TRUNCATE TABLE (within transaction)...")
            self.cursor.execute("TRUNCATE TABLE cenomi.leased_units CASCADE")
            # NOTE: No commit here - will commit only if entire load succeeds
            
            self.cursor.execute("SELECT COUNT(*) FROM cenomi.leased_units")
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
            # Load leases (only activated)
            logger.info("Loading activated leases...")
            self.cursor.execute("""
                SELECT pms_tenant_code, lease_id, contract_status
                FROM cenomi.leases 
                WHERE pms_tenant_code IS NOT NULL
                  AND contract_status = 'Activated'
            """)
            for pms_tenant_code, lease_id, contract_status in self.cursor.fetchall():
                self.lease_cache[pms_tenant_code.strip()] = {
                    'lease_id': lease_id,
                    'contract_status': contract_status
                }
            logger.info(f"Loaded {len(self.lease_cache)} activated leases")
            
            # Load units
            logger.info("Loading units...")
            self.cursor.execute("""
                SELECT pms_unit_id, unit_id, unit_type, pms_unit_code
                FROM cenomi.units
                WHERE pms_unit_id IS NOT NULL
            """)
            for pms_unit_id, unit_id, unit_type, pms_unit_code in self.cursor.fetchall():
                self.unit_cache[pms_unit_id] = {
                    'unit_id': unit_id,
                    'unit_type': unit_type or '',
                    'pms_unit_code': pms_unit_code or ''
                }
            logger.info(f"Loaded {len(self.unit_cache)} units")
            
            # Load properties
            logger.info("Loading properties...")
            self.cursor.execute("""
                SELECT pms_property_code, property_id
                FROM cenomi.properties 
                WHERE pms_property_code IS NOT NULL
            """)
            for pms_property_code, property_id in self.cursor.fetchall():
                self.property_cache[pms_property_code.strip()] = property_id
            logger.info(f"Loaded {len(self.property_cache)} properties")
            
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
    
    def parse_int(self, value: str) -> Optional[int]:
        """Parse integer value from CSV."""
        if not value or value.strip() == '':
            return None
        try:
            return int(value.strip())
        except:
            logger.debug(f"Could not parse integer: {value}")
            return None
    
    def deduplicate_leased_units(self, rows: List[Dict]) -> List[Dict]:
        """
        Deduplicate leased units by (lease_code, unit_id), keeping latest by created_date.
        """
        grouped = defaultdict(list)
        
        for row in rows:
            lease_code = row.get('Lease_Code', '').strip()
            unit_id = row.get('UnitID', '').strip()
            if lease_code and unit_id:
                key = (lease_code, unit_id)
                grouped[key].append(row)
        
        deduplicated = []
        for key, group_rows in grouped.items():
            # Sort by created_date descending if available, otherwise take first
            try:
                sorted_rows = sorted(
                    group_rows,
                    key=lambda r: self.parse_date(r.get('created_date', '')) or datetime.min,
                    reverse=True
                )
                deduplicated.append(sorted_rows[0])
            except:
                deduplicated.append(group_rows[0])
        
        logger.info(f"Deduplicated {len(rows)} rows to {len(deduplicated)} unique leased units")
        return deduplicated
    
    def transform_row(self, row: Dict) -> Tuple[Optional[Dict], Optional[str]]:
        """Transform a CSV row into database-ready format."""
        try:
            lease_code = row.get('Lease_Code', '').strip() or row.get('Tenant_Code', '').strip()
            unit_id_pms = self.parse_int(row.get('UnitID', ''))
            
            # Lookup lease
            lease_data = self.lease_cache.get(lease_code)
            if not lease_data:
                logger.debug(f"Missing or non-activated lease for Lease_Code: {lease_code}")
                self.stats['skipped_missing_lease'] += 1
                return (None, 'Missing lease')
            
            lease_id = lease_data['lease_id']
            contract_status = lease_data['contract_status']
            
            if contract_status != 'Activated':
                logger.debug(f"Lease {lease_code} is not Activated (status: {contract_status})")
                self.stats['skipped_non_activated'] += 1
                return (None, 'Non-activated lease')
            
            # Lookup unit
            if not unit_id_pms:
                logger.debug(f"Missing UnitID for Lease_Code: {lease_code}")
                self.stats['skipped_missing_unit_id'] += 1
                return (None, 'Missing UnitID')
            
            unit_data = self.unit_cache.get(unit_id_pms)
            if not unit_data:
                logger.debug(f"Missing unit for UnitID: {unit_id_pms}")
                self.stats['skipped_missing_unit'] += 1
                return (None, 'Missing unit')
            
            unit_id = unit_data['unit_id']
            unit_type = unit_data['unit_type']
            unit_code = unit_data['pms_unit_code']
            
            # Parse dates - handle multiple field name variations
            start_date = self.parse_date(
                row.get('LeaseStartDate', '') or 
                row.get('lease_start_date', '') or
                row.get('Lease_Start_Date', '')
            )
            # Handle both LeaseEndDate and LeaseEnddate (lowercase 'd')
            end_date = self.parse_date(
                row.get('LeaseEndDate', '') or 
                row.get('LeaseEnddate', '') or
                row.get('lease_end_date', '') or
                row.get('Lease_End_Date', '')
            )
            # Handle multiple move-in date field variations
            move_in_date = self.parse_date(
                row.get('UnitMoveIn', '') or 
                row.get('unitmovein', '') or
                row.get('leasemovein', '') or
                row.get('Unit_Move_In', '') or
                row.get('Lease_Move_In', '')
            )
            
            # Parse CreatedDate and LastModifiedDate from CSV
            # Handle multiple field name variations
            created_at = self.parse_date(
                row.get('CreatedDate', '') or 
                row.get('created_date', '') or
                row.get('Created_Date', '')
            )
            updated_on = self.parse_date(
                row.get('LastModifiedDate', '') or 
                row.get('last_modified_date', '') or
                row.get('Last_Modified_Date', '')
            )
            
            # If dates are not available, use current timestamp as fallback
            if not created_at:
                created_at = datetime.now()
            if not updated_on:
                updated_on = datetime.now()
            
            transformed = {
                'lease_id': lease_id,
                'unit_id': unit_id,
                'unit_code': unit_code,
                'unit_type': unit_type,
                'start_date': start_date,
                'end_date': end_date,
                'move_in_date': move_in_date,
                'updated_on': updated_on,
                'created_at': created_at,
                'amend_status': row.get('AmendStatus', '').strip() or None,
                'amend_type': row.get('AmendType', '').strip() or None
            }
            
            return (transformed, None)  # Return tuple: (result, skip_reason)
            
        except Exception as e:
            logger.error(f"Error transforming row: {e}")
            logger.debug(f"Problematic row: {row}")
            return (None, f'Error: {str(e)}')
    
    def batch_insert(self, rows_data: list) -> Tuple[int, int]:
        """
        Batch insert rows with UPSERT logic.
        Updates existing records only if CSV LastModifiedDate is newer than database updated_on.
        Preserves lease_id and unit_id (they're part of the unique constraint).
        """
        if not rows_data:
            return 0, 0
        
        try:
            columns = [
                'lease_id', 'unit_id', 'unit_code', 'unit_type',
                'start_date', 'end_date', 'move_in_date',
                'updated_on', 'created_at', 'amend_status', 'amend_type'
            ]
            
            values = [tuple(row[col] for col in columns) for row in rows_data]
            
            upsert_sql = """
                INSERT INTO cenomi.leased_units (
                    lease_id, unit_id, unit_code, unit_type,
                    start_date, end_date, move_in_date,
                    updated_on, created_at, amend_status, amend_type
                ) VALUES %s
                ON CONFLICT ON CONSTRAINT uq_leased_units_lease_id_unit_id
                DO UPDATE SET
                    unit_code = EXCLUDED.unit_code,
                    unit_type = EXCLUDED.unit_type,
                    start_date = EXCLUDED.start_date,
                    end_date = EXCLUDED.end_date,
                    move_in_date = EXCLUDED.move_in_date,
                    updated_on = EXCLUDED.updated_on,
                    amend_status = EXCLUDED.amend_status,
                    amend_type = EXCLUDED.amend_type
                    -- Note: lease_id and unit_id are NOT updated (part of unique constraint)
                    -- Note: created_at is NOT updated (preserves original creation time)
                WHERE EXCLUDED.updated_on IS NOT NULL
                  AND (
                      EXCLUDED.updated_on > cenomi.leased_units.updated_on
                      OR cenomi.leased_units.updated_on IS NULL
                  )
            """
            
            extras.execute_values(self.cursor, upsert_sql, values, page_size=len(values))
            return len(rows_data), 0
            
        except Exception as e:
            logger.error(f"Batch upsert failed: {e}")
            return 0, len(rows_data)
    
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
            logger.info("Deduplicating leased units...")
            deduplicated_rows = self.deduplicate_leased_units(all_rows)
            
            # Process leased units
            progress = tqdm(total=len(deduplicated_rows), desc="Loading leased units", unit="rows")
            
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
                        successful, failed = self.batch_insert(batch_buffer)
                        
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
                            successful, failed = self.batch_insert(batch_buffer)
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
                        'lease_code': row.get('Lease_Code') or row.get('Tenant_Code'),
                        'error': str(e)
                    })
            
            # Insert any remaining rows in buffer
            if batch_buffer:
                successful, failed = self.batch_insert(batch_buffer)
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
            else:
                logger.info("Data load completed (will commit after post-processing)")
            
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
            if file_stats['skipped_rows'] > 0:
                logger.info(f"  - Missing lease:          {self.stats['skipped_missing_lease']:,}")
                logger.info(f"  - Non-activated lease:   {self.stats['skipped_non_activated']:,}")
                logger.info(f"  - Missing unit:           {self.stats['skipped_missing_unit']:,}")
                logger.info(f"  - Missing UnitID:         {self.stats['skipped_missing_unit_id']:,}")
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
            logger.info(f"  - Non-activated lease:    {self.stats['skipped_non_activated']:,}")
            logger.info(f"  - Missing unit:           {self.stats['skipped_missing_unit']:,}")
            logger.info(f"  - Missing UnitID:         {self.stats['skipped_missing_unit_id']:,}")
        logger.info("=" * 80)
        
        if self.stats['failed_rows'] > 0:
            logger.warning(f"Check leased_units_loader_errors.log for details on failed rows")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description='Load leased units data from CSV to PostgreSQL'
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
        help='TRUNCATE the leased_units table before loading (WARNING: deletes all existing data)'
    )
    parser.add_argument(
        '--tunnel',
        action='store_true',
        help='Use SSH tunnel to connect to database (requires SSH_HOST, SSH_USER, SSH_KEY_FILE, DB_HOST environment variables)'
    )
    
    args = parser.parse_args()
    
    loader = LeasedUnitsLoader(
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
            with open('leased_units_loader_errors.log', 'w') as f:
                f.write("File,Row Number,Lease_Code,Error\n")
                for error in loader.error_log:
                    f.write(f"{error.get('file', 'unknown')},{error['row_number']},{error.get('lease_code', '')},{error['error']}\n")
            logger.info(f"Error log written to leased_units_loader_errors.log")


if __name__ == '__main__':
    main()

