#!/usr/bin/env python3
"""
CSV to PostgreSQL Invoice Loader
Loads invoice data from CSV into cenomi.invoices table with complex transformations.
"""

import sys
import csv
import logging
import uuid
import os
from datetime import datetime
from typing import Dict, Optional, Tuple
from decimal import Decimal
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
        logging.FileHandler('invoice_loader.log'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)


class InvoiceLoader:
    """Handles loading invoice data from CSV to PostgreSQL."""
    
    def __init__(self, db_url: str, csv_files: list, batch_size: int = 10000, use_tunnel: bool = False, insert_batch_size: int = 1000):
        """
        Initialize the loader.
        
        Args:
            db_url: PostgreSQL connection URL
            csv_files: List of paths to CSV files (or single path as string)
            batch_size: Number of rows per commit (default: 10000)
            use_tunnel: Whether to use SSH tunnel for connection
            insert_batch_size: Number of rows per batch insert (default: 1000)
        """
        self.db_url = db_url
        self.use_tunnel = use_tunnel
        self.tunnel = None
        # Handle both single file and list of files
        if isinstance(csv_files, str):
            self.csv_files = [csv_files]
        else:
            self.csv_files = csv_files
        self.batch_size = batch_size
        self.insert_batch_size = insert_batch_size
        self.conn = None
        self.cursor = None
        
        # Lookup caches
        self.tenant_profile_cache: Dict[str, Optional[str]] = {}
        self.lease_cache: Dict[str, Optional[Tuple[str, str]]] = {}  # lease_id, brand_id
        self.property_cache: Dict[str, Optional[str]] = {}
        
        # Statistics
        self.stats = {
            'total_rows': 0,
            'successful_inserts': 0,
            'failed_rows': 0,
            'skipped_rows': 0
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
                local_bind_address=('127.0.0.1', 0)  # Use any available local port
            )
            
            # Start the tunnel
            self.tunnel.start()
            logger.info(f"SSH tunnel established on local port {self.tunnel.local_bind_port}")
            
            # Modify database URL to use the tunnel
            # Parse the original URL and replace host/port
            import re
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
            # Setup SSH tunnel if required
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
        
        # Close SSH tunnel if it was used
        if self.tunnel:
            try:
                self.tunnel.stop()
                logger.info("SSH tunnel closed")
            except Exception as e:
                logger.warning(f"Error closing SSH tunnel: {e}")
    
    def truncate_table(self):
        """
        Truncate the cenomi.invoices table.
        WARNING: This deletes all existing data!
        """
        try:
            logger.warning("=" * 80)
            logger.warning("⚠️  TRUNCATING TABLE: cenomi.invoices")
            logger.warning("⚠️  This will DELETE ALL existing invoice data!")
            logger.warning("=" * 80)
            
            # Get count before truncate
            self.cursor.execute("SELECT COUNT(*) FROM cenomi.invoices")
            count_before = self.cursor.fetchone()[0]
            logger.info(f"Current record count: {count_before:,}")
            
            # Truncate the table
            logger.info("Executing TRUNCATE TABLE...")
            self.cursor.execute("TRUNCATE TABLE cenomi.invoices CASCADE")
            self.conn.commit()
            
            # Verify truncate
            self.cursor.execute("SELECT COUNT(*) FROM cenomi.invoices")
            count_after = self.cursor.fetchone()[0]
            
            if count_after == 0:
                logger.info(f"✓ Successfully truncated table (removed {count_before:,} records)")
            else:
                logger.warning(f"⚠️  Truncate may not have completed: {count_after} records remain")
            
            logger.info("=" * 80)
            
        except Exception as e:
            logger.error(f"Failed to truncate table: {e}")
            self.conn.rollback()
            raise
    
    def preload_lookups(self):
        """Preload lookup tables into memory for faster processing."""
        logger.info("Preloading lookup tables...")
        
        try:
            # Load tenant profiles
            logger.info("Loading tenant profiles...")
            self.cursor.execute("""
                SELECT customer_code, tenant_profile_id 
                FROM cenomi.tenant_profiles 
                WHERE customer_code IS NOT NULL
            """)
            for customer_code, tenant_profile_id in self.cursor.fetchall():
                self.tenant_profile_cache[customer_code.strip()] = tenant_profile_id
            logger.info(f"Loaded {len(self.tenant_profile_cache)} tenant profiles")
            
            # Load leases
            logger.info("Loading leases...")
            self.cursor.execute("""
                SELECT pms_tenant_code, lease_id, brand_id 
                FROM cenomi.leases 
                WHERE pms_tenant_code IS NOT NULL
            """)
            for pms_tenant_code, lease_id, brand_id in self.cursor.fetchall():
                self.lease_cache[pms_tenant_code.strip()] = (lease_id, brand_id)
            logger.info(f"Loaded {len(self.lease_cache)} leases")
            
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
        """
        Parse date string from CSV. Handles multiple date formats.
        If parsing fails, return None.
        
        Args:
            date_str: Date string from CSV
            
        Returns:
            datetime object or None
        """
        if not date_str or date_str.strip() == '':
            return None
        
        date_str = date_str.strip()
        
        # Skip invalid date indicators
        if date_str in ['00:00.0', '0:00:00', '00:00:00']:
            return None
        
        # Try various date formats
        formats = [
            '%Y-%m-%d %H:%M:%S',     # 2017-04-19 19:01:31
            '%Y-%m-%d %H:%M:%S.%f',   # 2017-04-19 19:01:31.123
            '%Y-%m-%d',               # 2017-04-19
            '%m/%d/%Y %H:%M:%S',      # 04/19/2017 19:01:31
            '%m/%d/%Y',               # 04/19/2017
            '%d/%m/%Y %H:%M:%S',      # 19/04/2017 19:01:31
            '%d/%m/%Y',               # 19/04/2017
            '%Y/%m/%d %H:%M:%S',      # 2017/04/19 19:01:31
            '%Y/%m/%d',               # 2017/04/19
        ]
        
        for fmt in formats:
            try:
                parsed_date = datetime.strptime(date_str, fmt)
                # Validate it's a reasonable date (not too far in past or future)
                if parsed_date.year < 1900 or parsed_date.year > 2100:
                    logger.debug(f"Date out of reasonable range: {date_str}")
                    return None
                return parsed_date
            except ValueError:
                continue
        
        # If all formats fail, log and return None
        logger.debug(f"Could not parse date: {date_str}")
        return None
    
    def parse_decimal(self, value: str) -> Optional[Decimal]:
        """
        Parse decimal value from CSV.
        
        Args:
            value: String value
            
        Returns:
            Decimal or None
        """
        if not value or value.strip() == '':
            return Decimal('0.00')
        try:
            return Decimal(value.strip())
        except:
            logger.debug(f"Could not parse decimal: {value}")
            return Decimal('0.00')
    
    def lookup_tenant_profile_id(self, customer_code: str) -> Optional[str]:
        """Lookup tenant_profile_id by customer_code."""
        if not customer_code:
            return None
        customer_code = customer_code.strip()
        return self.tenant_profile_cache.get(customer_code)
    
    def lookup_lease_ids(self, lease_code: str) -> Tuple[Optional[str], Optional[str]]:
        """Lookup lease_id and brand_id by lease_code."""
        if not lease_code:
            return None, None
        lease_code = lease_code.strip()
        return self.lease_cache.get(lease_code, (None, None))
    
    def lookup_property_id(self, property_code: str) -> Optional[str]:
        """Lookup property_id by property_code."""
        if not property_code:
            return None
        property_code = property_code.strip()
        return self.property_cache.get(property_code)
    
    def transform_row(self, row: Dict) -> Optional[Dict]:
        """
        Transform a CSV row into database-ready format.
        
        Args:
            row: Dictionary from CSV DictReader
            
        Returns:
            Transformed dictionary or None if transformation fails
        """
        try:
            # Lookup foreign keys
            tenant_profile_id = self.lookup_tenant_profile_id(row.get('Customer_Code', ''))
            lease_id, brand_id = self.lookup_lease_ids(row.get('Lease_Code', ''))
            property_id = self.lookup_property_id(row.get('Property_Code', ''))
            
            # Log missing foreign keys
            if not tenant_profile_id:
                logger.debug(f"Missing tenant_profile_id for Customer_Code: {row.get('Customer_Code')}")
            if not lease_id:
                logger.debug(f"Missing lease_id for Lease_Code: {row.get('Lease_Code')}")
            if not property_id:
                logger.debug(f"Missing property_id for Property_Code: {row.get('Property_Code')}")
            
            # Parse dates
            invoice_date = self.parse_date(row.get('Invoice_Date', ''))
            due_date = self.parse_date(row.get('Due_Date', ''))
            post_date = self.parse_date(row.get('Postdate', ''))
            pms_created_date = self.parse_date(row.get('CreatedDate', ''))
            pms_last_modified_date = self.parse_date(row.get('LastModifiedDate', ''))
            
            # Log parsed dates for debugging (only for first few rows)
            if hasattr(self, '_date_debug_count'):
                self._date_debug_count += 1
            else:
                self._date_debug_count = 1
            
            if self._date_debug_count <= 5:
                logger.info(f"Row {self._date_debug_count} date parsing:")
                logger.info(f"  Invoice_Date: '{row.get('Invoice_Date')}' -> {invoice_date}")
                logger.info(f"  Due_Date: '{row.get('Due_Date')}' -> {due_date}")
                logger.info(f"  Postdate: '{row.get('Postdate')}' -> {post_date}")
                logger.info(f"  CreatedDate: '{row.get('CreatedDate')}' -> {pms_created_date}")
                logger.info(f"  LastModifiedDate: '{row.get('LastModifiedDate')}' -> {pms_last_modified_date}")
            
            # Parse HMY as int8
            pms_hmy = None
            try:
                pms_hmy = int(row.get('HMY', 0)) if row.get('HMY') else None
            except ValueError:
                logger.debug(f"Could not parse HMY: {row.get('HMY')}")
            
            # Build transformed row
            transformed = {
                'invoice_id': str(uuid.uuid4()),
                'tenant_profile_id': tenant_profile_id,
                'lease_id': lease_id,
                'charge_code': row.get('Charge_Code', '').strip() or None,
                'charge_name': row.get('Charge_Name', '').strip() or None,
                'net_amount': self.parse_decimal(row.get('Net_Amount', '0')),
                'vat_amount': self.parse_decimal(row.get('Vat_Amount', '0')),
                'gross_amount': self.parse_decimal(row.get('Gross_Amount', '0')),
                'paid_amount': self.parse_decimal(row.get('Paid_amount', '0')),
                'balance': self.parse_decimal(row.get('Balance', '0')),
                'payment_status': row.get('Payment_Status', '').strip() or None,
                'invoice_date': invoice_date,
                'due_date': due_date,
                'post_date': post_date,
                'payment_date': None,
                'property_id': property_id,
                'currency': row.get('Currency', '').strip() or None,
                'doc_seq': row.get('Doc_Seq', '').strip() or None,
                'brand_id': brand_id,
                'transaction_date': None,
                'pms_created_date': pms_created_date,
                'pms_last_modified_date': pms_last_modified_date,
                'created_at': datetime.now(),
                'updated_at': datetime.now(),
                'created_by': None,
                'updated_by': None,
                'pms_hmy': pms_hmy
            }
            
            return transformed
            
        except Exception as e:
            logger.error(f"Error transforming row: {e}")
            logger.debug(f"Problematic row: {row}")
            return None
    
    def batch_insert_simple(self, rows_data: list) -> Tuple[int, int]:
        """
        Batch insert rows using execute_values for maximum performance.
        Simple INSERT with ON CONFLICT DO NOTHING (no update logic).
        
        Args:
            rows_data: List of transformed row dictionaries
            
        Returns:
            Tuple of (successful_count, failed_count)
        """
        if not rows_data:
            return 0, 0
        
        try:
            # Prepare the values as tuples in correct order
            columns = [
                'invoice_id', 'tenant_profile_id', 'lease_id', 'charge_code', 'charge_name',
                'net_amount', 'vat_amount', 'gross_amount', 'paid_amount', 'balance',
                'payment_status', 'invoice_date', 'due_date', 'post_date', 'payment_date',
                'property_id', 'currency', 'doc_seq', 'brand_id', 'transaction_date',
                'pms_created_date', 'pms_last_modified_date', 'created_at', 'updated_at',
                'created_by', 'updated_by', 'pms_hmy'
            ]
            
            values = [tuple(row[col] for col in columns) for row in rows_data]
            
            # Use execute_values for batch insert
            insert_sql = """
                INSERT INTO cenomi.invoices (
                    invoice_id, tenant_profile_id, lease_id, charge_code, charge_name,
                    net_amount, vat_amount, gross_amount, paid_amount, balance,
                    payment_status, invoice_date, due_date, post_date, payment_date,
                    property_id, currency, doc_seq, brand_id, transaction_date,
                    pms_created_date, pms_last_modified_date, created_at, updated_at,
                    created_by, updated_by, pms_hmy
                ) VALUES %s
                ON CONFLICT (pms_hmy) DO NOTHING
            """
            
            extras.execute_values(self.cursor, insert_sql, values, page_size=len(values))
            return len(rows_data), 0
            
        except Exception as e:
            logger.error(f"Batch insert failed: {e}")
            return 0, len(rows_data)
    
    def batch_insert_upsert(self, rows_data: list) -> Tuple[int, int]:
        """
        Batch insert rows with UPSERT logic using execute_values.
        Simpler UPSERT: updates only if newer pms_last_modified_date.
        
        Args:
            rows_data: List of transformed row dictionaries
            
        Returns:
            Tuple of (successful_count, failed_count)
        """
        if not rows_data:
            return 0, 0
        
        try:
            # Prepare the values as tuples in correct order
            columns = [
                'invoice_id', 'tenant_profile_id', 'lease_id', 'charge_code', 'charge_name',
                'net_amount', 'vat_amount', 'gross_amount', 'paid_amount', 'balance',
                'payment_status', 'invoice_date', 'due_date', 'post_date', 'payment_date',
                'property_id', 'currency', 'doc_seq', 'brand_id', 'transaction_date',
                'pms_created_date', 'pms_last_modified_date', 'created_at', 'updated_at',
                'created_by', 'updated_by', 'pms_hmy'
            ]
            
            values = [tuple(row[col] for col in columns) for row in rows_data]
            
            # Use execute_values with simplified UPSERT (only update if newer)
            upsert_sql = """
                INSERT INTO cenomi.invoices (
                    invoice_id, tenant_profile_id, lease_id, charge_code, charge_name,
                    net_amount, vat_amount, gross_amount, paid_amount, balance,
                    payment_status, invoice_date, due_date, post_date, payment_date,
                    property_id, currency, doc_seq, brand_id, transaction_date,
                    pms_created_date, pms_last_modified_date, created_at, updated_at,
                    created_by, updated_by, pms_hmy
                ) VALUES %s
                ON CONFLICT (pms_hmy) 
                DO UPDATE SET
                    tenant_profile_id = EXCLUDED.tenant_profile_id,
                    lease_id = EXCLUDED.lease_id,
                    charge_code = EXCLUDED.charge_code,
                    charge_name = EXCLUDED.charge_name,
                    net_amount = EXCLUDED.net_amount,
                    vat_amount = EXCLUDED.vat_amount,
                    gross_amount = EXCLUDED.gross_amount,
                    paid_amount = EXCLUDED.paid_amount,
                    balance = EXCLUDED.balance,
                    payment_status = EXCLUDED.payment_status,
                    invoice_date = EXCLUDED.invoice_date,
                    due_date = EXCLUDED.due_date,
                    post_date = EXCLUDED.post_date,
                    payment_date = EXCLUDED.payment_date,
                    property_id = EXCLUDED.property_id,
                    currency = EXCLUDED.currency,
                    doc_seq = EXCLUDED.doc_seq,
                    brand_id = EXCLUDED.brand_id,
                    transaction_date = EXCLUDED.transaction_date,
                    pms_created_date = EXCLUDED.pms_created_date,
                    pms_last_modified_date = EXCLUDED.pms_last_modified_date,
                    updated_at = EXCLUDED.updated_at
                WHERE EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date
                   OR cenomi.invoices.pms_last_modified_date IS NULL
            """
            
            extras.execute_values(self.cursor, upsert_sql, values, page_size=len(values))
            return len(rows_data), 0
            
        except Exception as e:
            logger.error(f"Batch upsert failed: {e}")
            return 0, len(rows_data)
    
    def _insert_row_with_upsert(self, row_data: Dict) -> Tuple[bool, Optional[str]]:
        """
        Insert a single row with full UPSERT logic.
        If pms_hmy already exists, compare pms_last_modified_date and update if newer.
        
        Args:
            row_data: Transformed row data
            
        Returns:
            Tuple of (success: bool, error_message: str or None)
        """
        try:
            # Use INSERT with ON CONFLICT to handle duplicates
            upsert_sql = """
                INSERT INTO cenomi.invoices (
                    invoice_id, tenant_profile_id, lease_id, charge_code, charge_name,
                    net_amount, vat_amount, gross_amount, paid_amount, balance,
                    payment_status, invoice_date, due_date, post_date, payment_date,
                    property_id, currency, doc_seq, brand_id, transaction_date,
                    pms_created_date, pms_last_modified_date, created_at, updated_at,
                    created_by, updated_by, pms_hmy
                ) VALUES (
                    %(invoice_id)s, %(tenant_profile_id)s, %(lease_id)s, %(charge_code)s, %(charge_name)s,
                    %(net_amount)s, %(vat_amount)s, %(gross_amount)s, %(paid_amount)s, %(balance)s,
                    %(payment_status)s, %(invoice_date)s, %(due_date)s, %(post_date)s, %(payment_date)s,
                    %(property_id)s, %(currency)s, %(doc_seq)s, %(brand_id)s, %(transaction_date)s,
                    %(pms_created_date)s, %(pms_last_modified_date)s, %(created_at)s, %(updated_at)s,
                    %(created_by)s, %(updated_by)s, %(pms_hmy)s
                )
                ON CONFLICT (pms_hmy) 
                DO UPDATE SET
                    tenant_profile_id = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.tenant_profile_id
                        ELSE cenomi.invoices.tenant_profile_id
                    END,
                    lease_id = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.lease_id
                        ELSE cenomi.invoices.lease_id
                    END,
                    charge_code = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.charge_code
                        ELSE cenomi.invoices.charge_code
                    END,
                    charge_name = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.charge_name
                        ELSE cenomi.invoices.charge_name
                    END,
                    net_amount = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.net_amount
                        ELSE cenomi.invoices.net_amount
                    END,
                    vat_amount = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.vat_amount
                        ELSE cenomi.invoices.vat_amount
                    END,
                    gross_amount = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.gross_amount
                        ELSE cenomi.invoices.gross_amount
                    END,
                    paid_amount = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.paid_amount
                        ELSE cenomi.invoices.paid_amount
                    END,
                    balance = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.balance
                        ELSE cenomi.invoices.balance
                    END,
                    payment_status = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.payment_status
                        ELSE cenomi.invoices.payment_status
                    END,
                    invoice_date = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.invoice_date
                        ELSE cenomi.invoices.invoice_date
                    END,
                    due_date = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.due_date
                        ELSE cenomi.invoices.due_date
                    END,
                    post_date = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.post_date
                        ELSE cenomi.invoices.post_date
                    END,
                    payment_date = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.payment_date
                        ELSE cenomi.invoices.payment_date
                    END,
                    property_id = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.property_id
                        ELSE cenomi.invoices.property_id
                    END,
                    currency = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.currency
                        ELSE cenomi.invoices.currency
                    END,
                    doc_seq = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.doc_seq
                        ELSE cenomi.invoices.doc_seq
                    END,
                    brand_id = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.brand_id
                        ELSE cenomi.invoices.brand_id
                    END,
                    transaction_date = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.transaction_date
                        ELSE cenomi.invoices.transaction_date
                    END,
                    pms_created_date = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.pms_created_date
                        ELSE cenomi.invoices.pms_created_date
                    END,
                    pms_last_modified_date = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.pms_last_modified_date
                        ELSE cenomi.invoices.pms_last_modified_date
                    END,
                    updated_at = CASE 
                        WHEN EXCLUDED.pms_last_modified_date > cenomi.invoices.pms_last_modified_date 
                             OR cenomi.invoices.pms_last_modified_date IS NULL
                        THEN EXCLUDED.updated_at
                        ELSE cenomi.invoices.updated_at
                    END
            """
            
            self.cursor.execute(upsert_sql, row_data)
            return True, None
            
        except Exception as e:
            error_msg = str(e)
            logger.error(f"Failed to upsert row: {error_msg}")
            logger.debug(f"Row data: {row_data}")
            return False, error_msg
    
    def load_data(self):
        """Main method to load data from CSV to database."""
        logger.info(f"Starting data load from {len(self.csv_files)} file(s)")
        
        # Process each CSV file
        for file_index, csv_file in enumerate(self.csv_files, 1):
            logger.info(f"Processing file {file_index}/{len(self.csv_files)}: {csv_file}")
            # First file uses fast batch insert (assuming empty DB)
            # Subsequent files use UPSERT logic for updates
            use_upsert = (file_index > 1)
            self._load_single_file(csv_file, file_index, use_upsert=use_upsert)
        
        # Write error log if there are errors
        if self.error_log:
            with open('invoice_loader_errors.log', 'w') as f:
                f.write("File,Row Number,PMS HMY,Error\n")
                for error in self.error_log:
                    f.write(f"{error.get('file', 'unknown')},{error['row_number']},{error['pms_hmy']},{error['error']}\n")
            logger.info(f"Error log written to invoice_loader_errors.log")
    
    def _load_single_file(self, csv_file: str, file_index: int, use_upsert: bool = False):
        """
        Load data from a single CSV file.
        
        Args:
            csv_file: Path to CSV file
            file_index: Index of file being processed
            use_upsert: If True, use UPSERT logic; if False, use simple batch INSERT
        """
        insert_mode = "UPSERT (with conflict resolution)" if use_upsert else "BATCH INSERT (fast mode)"
        logger.info(f"Insert mode: {insert_mode}")
        
        try:
            # Count total rows for progress bar
            with open(csv_file, 'r', encoding='utf-8') as f:
                total_rows = sum(1 for _ in f) - 1  # Subtract header
            
            logger.info(f"Total rows in this file: {total_rows}")
            file_stats = {
                'total_rows': total_rows,
                'successful_inserts': 0,
                'failed_rows': 0,
                'skipped_rows': 0
            }
            
            # Open CSV file
            with open(csv_file, 'r', encoding='utf-8') as f:
                reader = csv.DictReader(f)
                
                # Progress bar
                progress = tqdm(total=total_rows, desc=f"File {file_index}: Loading invoices", unit="rows")
                
                row_count = 0
                savepoint_count = 0
                batch_buffer = []  # Buffer for batch inserts
                
                for row in reader:
                    row_count += 1
                    
                    try:
                        # Transform row
                        transformed = self.transform_row(row)
                        
                        if transformed is None:
                            file_stats['skipped_rows'] += 1
                            self.stats['skipped_rows'] += 1
                            progress.update(1)
                            continue
                        
                        # Add to batch buffer
                        batch_buffer.append(transformed)
                        
                        # Process batch when it reaches insert_batch_size
                        if len(batch_buffer) >= self.insert_batch_size:
                            if use_upsert:
                                successful, failed = self.batch_insert_upsert(batch_buffer)
                            else:
                                successful, failed = self.batch_insert_simple(batch_buffer)
                            
                            file_stats['successful_inserts'] += successful
                            self.stats['successful_inserts'] += successful
                            file_stats['failed_rows'] += failed
                            self.stats['failed_rows'] += failed
                            
                            # Clear buffer
                            batch_buffer = []
                        
                    except Exception as e:
                        file_stats['failed_rows'] += 1
                        self.stats['failed_rows'] += 1
                        logger.error(f"Error processing row {row_count}: {e}")
                        self.error_log.append({
                            'file': csv_file,
                            'row_number': row_count,
                            'pms_hmy': row.get('HMY'),
                            'error': str(e)
                        })
                    
                    # Commit at batch_size boundaries
                    if row_count % self.batch_size == 0:
                        # Insert remaining batch buffer before commit
                        if batch_buffer:
                            if use_upsert:
                                successful, failed = self.batch_insert_upsert(batch_buffer)
                            else:
                                successful, failed = self.batch_insert_simple(batch_buffer)
                            
                            file_stats['successful_inserts'] += successful
                            self.stats['successful_inserts'] += successful
                            file_stats['failed_rows'] += failed
                            self.stats['failed_rows'] += failed
                            batch_buffer = []
                        
                        try:
                            self.conn.commit()
                            savepoint_count += 1
                            logger.info(f"Committed batch at row {row_count}")
                        except Exception as e:
                            logger.error(f"Failed to commit batch: {e}")
                            self.conn.rollback()
                    
                    progress.update(1)
                
                # Insert any remaining rows in buffer
                if batch_buffer:
                    if use_upsert:
                        successful, failed = self.batch_insert_upsert(batch_buffer)
                    else:
                        successful, failed = self.batch_insert_simple(batch_buffer)
                    
                    file_stats['successful_inserts'] += successful
                    self.stats['successful_inserts'] += successful
                    file_stats['failed_rows'] += failed
                    self.stats['failed_rows'] += failed
                
                # Final commit
                try:
                    self.conn.commit()
                    logger.info("Final commit completed")
                except Exception as e:
                    logger.error(f"Failed final commit: {e}")
                    self.conn.rollback()
                
                progress.close()
            
            # Update total stats
            self.stats['total_rows'] += file_stats['total_rows']
            
            # Log file summary
            logger.info("=" * 80)
            logger.info(f"FILE {file_index} SUMMARY: {csv_file}")
            logger.info("=" * 80)
            logger.info(f"Rows in file:           {file_stats['total_rows']:,}")
            logger.info(f"Successful inserts:     {file_stats['successful_inserts']:,}")
            logger.info(f"Failed rows:            {file_stats['failed_rows']:,}")
            logger.info(f"Skipped rows:           {file_stats['skipped_rows']:,}")
            logger.info("=" * 80)
            
        except Exception as e:
            logger.error(f"Fatal error loading file {csv_file}: {e}")
            raise
    
    def print_summary(self):
        """Print summary statistics."""
        logger.info("=" * 80)
        logger.info("OVERALL LOAD SUMMARY")
        logger.info("=" * 80)
        logger.info(f"Files processed:        {len(self.csv_files)}")
        logger.info(f"Total rows processed:   {self.stats['total_rows']:,}")
        logger.info(f"Successful inserts:     {self.stats['successful_inserts']:,}")
        logger.info(f"Failed rows:            {self.stats['failed_rows']:,}")
        logger.info(f"Skipped rows:           {self.stats['skipped_rows']:,}")
        logger.info("=" * 80)
        
        if self.stats['failed_rows'] > 0:
            logger.warning(f"Check invoice_loader_errors.log for details on failed rows")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description='Load invoice data from CSV to PostgreSQL'
    )
    parser.add_argument(
        '--db-url',
        required=True,
        help='PostgreSQL connection URL (e.g., postgresql://user:pass@host:port/dbname)'
    )
    parser.add_argument(
        '--files',
        choices=['file1', 'file2', 'both'],
        default='both',
        help='Which file(s) to load: file1 (data output 2.csv), file2 (XX_CC_TP_CustomerInvoice_V1), or both (default: both)'
    )
    parser.add_argument(
        '--csv-files',
        nargs='+',
        help='Custom CSV file path(s) - overrides --files option'
    )
    parser.add_argument(
        '--batch-size',
        type=int,
        default=10000,
        help='Number of rows per savepoint (default: 10000)'
    )
    parser.add_argument(
        '--truncate',
        action='store_true',
        help='TRUNCATE the invoices table before loading (WARNING: deletes all existing data)'
    )
    parser.add_argument(
        '--tunnel',
        action='store_true',
        help='Use SSH tunnel to connect to database (requires SSH_HOST, SSH_USER, SSH_KEY_FILE, DB_HOST environment variables)'
    )
    
    args = parser.parse_args()
    
    # Determine which files to load
    if args.csv_files:
        # Custom files provided
        csv_files = args.csv_files
    else:
        # Use predefined files based on --files parameter
        file1 = 'data output 2.csv'
        file2 = 'XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv'
        
        if args.files == 'file1':
            csv_files = [file1]
        elif args.files == 'file2':
            csv_files = [file2]
        else:  # both
            csv_files = [file1, file2]
    
    loader = InvoiceLoader(
        db_url=args.db_url,
        csv_files=csv_files,
        batch_size=args.batch_size,
        use_tunnel=args.tunnel,
        insert_batch_size=1000  # Batch 1000 rows per insert
    )
    
    try:
        loader.connect()
        
        # Truncate table if requested
        if args.truncate:
            loader.truncate_table()
        
        loader.preload_lookups()
        loader.load_data()
        loader.print_summary()
    except Exception as e:
        logger.error(f"Failed to complete data load: {e}")
        sys.exit(1)
    finally:
        loader.disconnect()


if __name__ == '__main__':
    main()

