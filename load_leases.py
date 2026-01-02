#!/usr/bin/env python3
"""
CSV to PostgreSQL Lease Loader
Loads lease data from CSV into cenomi.leases table with complex transformations.
"""

import sys
import csv
import logging
import uuid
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
        logging.FileHandler('lease_loader.log'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)


# Status mapping
STATUS_MAP = {
    "Activated": 3004,
    "Superseded": 3001,
    "In Process": 3000,
    "Cancelled": 3002,
    "Ready": 3003,
    "Approved": 3004
}


class LeaseLoader:
    """Handles loading lease data from CSV to PostgreSQL."""
    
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
        self.tenant_profile_cache: Dict[str, Dict] = {}  # customer_code -> {tenant_profile_id, company_name, company_name_ar, parent_tenant_profile_id}
        self.property_cache: Dict[str, Dict] = {}  # pms_property_code -> {property_id, marketing_name, marketing_name_ar}
        self.brand_cache: Dict[str, str] = {}  # pms_brand_code -> brand_id
        self.unit_cache: Dict[Tuple[str, str], Dict] = {}  # (unit_code, property_id) -> {unit_id, area, market_rent}
        
        # Statistics
        self.stats = {
            'total_rows': 0,
            'successful_inserts': 0,
            'failed_rows': 0,
            'skipped_rows': 0,
            'skipped_missing_tenant': 0,
            'skipped_missing_property': 0,
            'skipped_invalid_tenant_id': 0,
            'brands_upserted': 0
        }
        
        self.error_log = []
        self.skipped_rows_data = []  # Store full skipped rows with reason
        self.lease_map: Dict[str, str] = {}  # tenant_code -> lease_id
        self.unit_codes_by_tenant: Dict[str, List[str]] = defaultdict(set)  # tenant_code -> set of unit_codes
    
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
    
    def preload_lookups(self):
        """Preload lookup tables into memory for faster processing."""
        logger.info("Preloading lookup tables...")
        
        try:
            # Load tenant profiles
            logger.info("Loading tenant profiles...")
            self.cursor.execute("""
                SELECT customer_code, tenant_profile_id, company_name, 
                       company_name_ar, parent_tenant_profile_id
                FROM cenomi.tenant_profiles 
                WHERE customer_code IS NOT NULL
            """)
            for customer_code, tenant_profile_id, company_name, company_name_ar, parent_tenant_profile_id in self.cursor.fetchall():
                self.tenant_profile_cache[customer_code.strip()] = {
                    'tenant_profile_id': tenant_profile_id,
                    'company_name': company_name or '',
                    'company_name_ar': company_name_ar or '',
                    'parent_tenant_profile_id': parent_tenant_profile_id
                }
            logger.info(f"Loaded {len(self.tenant_profile_cache)} tenant profiles")
            
            # Load properties
            logger.info("Loading properties...")
            self.cursor.execute("""
                SELECT pms_property_code, property_id, marketing_name, marketing_name_ar
                FROM cenomi.properties 
                WHERE pms_property_code IS NOT NULL
            """)
            for pms_property_code, property_id, marketing_name, marketing_name_ar in self.cursor.fetchall():
                self.property_cache[pms_property_code.strip()] = {
                    'property_id': property_id,
                    'marketing_name': marketing_name or '',
                    'marketing_name_ar': marketing_name_ar or ''
                }
            logger.info(f"Loaded {len(self.property_cache)} properties")
            
            # Load existing brands
            logger.info("Loading existing brands...")
            self.cursor.execute("""
                SELECT pms_brand_code, brand_id, pms_brand_id
                FROM cenomi.brands 
                WHERE pms_brand_code IS NOT NULL
            """)
            for pms_brand_code, brand_id, pms_brand_id in self.cursor.fetchall():
                self.brand_cache[pms_brand_code.strip()] = brand_id
                if pms_brand_id:
                    # Also cache by pms_brand_id
                    self.brand_cache[f"pms_id_{pms_brand_id}"] = brand_id
            logger.info(f"Loaded {len(self.brand_cache)} existing brands")
            
            # Load units (for gross calculations)
            logger.info("Loading units...")
            self.cursor.execute("""
                SELECT pms_unit_code, property_id, unit_id, gross_leasable_area, budget
                FROM cenomi.units
                WHERE pms_unit_code IS NOT NULL
            """)
            for pms_unit_code, property_id, unit_id, gross_leasable_area, budget in self.cursor.fetchall():
                key = (pms_unit_code.strip(), property_id)
                self.unit_cache[key] = {
                    'unit_id': unit_id,
                    'area': gross_leasable_area or Decimal('0'),
                    'market_rent': budget or Decimal('0')
                }
            logger.info(f"Loaded {len(self.unit_cache)} units")
            
        except Exception as e:
            logger.error(f"Failed to preload lookups: {e}")
            raise
    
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
    
    def parse_decimal(self, value: str) -> Optional[Decimal]:
        """Parse decimal value from CSV."""
        if not value or value.strip() == '':
            return Decimal('0.00')
        try:
            return Decimal(value.strip())
        except:
            logger.debug(f"Could not parse decimal: {value}")
            return Decimal('0.00')
    
    def parse_int(self, value: str) -> Optional[int]:
        """Parse integer value from CSV."""
        if not value or value.strip() == '':
            return None
        try:
            return int(value.strip())
        except:
            logger.debug(f"Could not parse integer: {value}")
            return None
    
    def map_contract_status(self, status: str, end_date: Optional[datetime]) -> Tuple[int, str, str]:
        """
        Map contract status to process_status_id and display statuses.
        
        Returns:
            Tuple of (process_status_id, tenant_display_status, admin_display_status)
        """
        status = status.strip() if status else ''
        
        # Get base process_status_id
        process_status_id = STATUS_MAP.get(status, 3000)  # Default to "In Process"
        
        # Determine display statuses
        if status == "Superseded":
            if end_date and end_date > datetime.now():
                # Still active
                tenant_display_status = "Activate"
                admin_display_status = "Activate"
            else:
                # Terminated
                tenant_display_status = "Terminated"
                admin_display_status = "Terminated"
        elif status == "Activated":
            tenant_display_status = "Activate"
            admin_display_status = "Activate"
        elif status == "Cancelled":
            tenant_display_status = "Terminated"
            admin_display_status = "Terminated"
        else:
            # Default for In Process, Ready, Approved
            tenant_display_status = status
            admin_display_status = status
        
        return process_status_id, tenant_display_status, admin_display_status
    
    def extract_unique_brands(self, rows: List[Dict]) -> List[Dict]:
        """Extract unique brands from lease rows."""
        unique_brands = {}
        for row in rows:
            brand_id = row.get('Brand_id')
            brand_code = row.get('Brand_Code', '').strip()
            brand_name = row.get('Brand_Name', '').strip()
            customer_code = row.get('Customer_Code', '').strip()
            
            # Lookup tenant_profile_id from Customer_Code
            tenant_profile_data = self.tenant_profile_cache.get(customer_code)
            if not tenant_profile_data:
                continue
            
            tenant_profile_id = tenant_profile_data['tenant_profile_id']
            if not tenant_profile_id or tenant_profile_id == 0:
                continue
            
            # Parse brand_id
            brand_id_pms = self.parse_int(brand_id)
            if not brand_id_pms or brand_id_pms == 0:
                continue
            
            brand_key = (brand_id_pms, tenant_profile_id)
            if brand_key not in unique_brands:
                unique_brands[brand_key] = {
                    'brand_id': brand_id_pms,  # PMS Brand ID
                    'brand_name': brand_name,
                    'pms_brand_code': brand_code,
                    'tenant_profile_id': tenant_profile_id
                }
        
        return list(unique_brands.values())
    
    def upsert_brands(self, brands: List[Dict]) -> Dict[Tuple, str]:
        """
        UPSERT brands and return mapping of (brand_id, tenant_profile_id) -> returned_brand_id.
        """
        if not brands:
            return {}
        
        brand_map = {}
        
        try:
            for brand in brands:
                pms_brand_code = brand.get('pms_brand_code', '').strip()
                pms_brand_id = brand['brand_id']  # This is pms_brand_id from CSV
                
                # Check if brand already exists by pms_brand_id
                existing_brand_id = self.brand_cache.get(f"pms_id_{pms_brand_id}")
                
                # If not found by pms_brand_id, check by pms_brand_code
                if not existing_brand_id:
                    existing_brand_id = self.brand_cache.get(pms_brand_code)
                
                # If still not found, check database directly
                if not existing_brand_id:
                    self.cursor.execute("""
                        SELECT brand_id FROM cenomi.brands 
                        WHERE pms_brand_id = %s OR pms_brand_code = %s
                        LIMIT 1
                    """, (pms_brand_id, pms_brand_code))
                    result = self.cursor.fetchone()
                    if result:
                        existing_brand_id = result[0]
                        self.brand_cache[pms_brand_code] = existing_brand_id
                        self.brand_cache[f"pms_id_{pms_brand_id}"] = existing_brand_id
                
                if existing_brand_id:
                    brand_map[(brand['brand_id'], brand['tenant_profile_id'])] = existing_brand_id
                    continue
                
                # Insert new brand
                insert_sql = """
                    INSERT INTO cenomi.brands (
                        pms_brand_id, brand_name, pms_brand_code, tenant_profile_id
                    ) VALUES (%s, %s, %s, %s)
                    RETURNING brand_id
                """
                
                self.cursor.execute(insert_sql, (
                    pms_brand_id,
                    brand['brand_name'],
                    pms_brand_code,
                    brand['tenant_profile_id']
                ))
                
                result = self.cursor.fetchone()
                if result:
                    returned_brand_id = result[0]
                    brand_map[(brand['brand_id'], brand['tenant_profile_id'])] = returned_brand_id
                    self.brand_cache[pms_brand_code] = returned_brand_id
                    self.brand_cache[f"pms_id_{pms_brand_id}"] = returned_brand_id
                    self.stats['brands_upserted'] += 1
            
            return brand_map
            
        except Exception as e:
            logger.error(f"Failed to upsert brands: {e}")
            raise
    
    def transform_row(self, row: Dict, brand_map: Dict[Tuple, str]) -> Tuple[Optional[Dict], Optional[str]]:
        """
        Transform a CSV row into database-ready format.
        Returns tuple (transformed_data, skip_reason) or (None, skip_reason) if skipped.
        """
        try:
            tenant_code = row.get('Tenant_Code', '').strip()
            customer_code = row.get('Customer_Code', '').strip()
            property_code = row.get('Property_Code', '').strip()
            unit_code = row.get('Unit_Code', '').strip()
            
            # Lookup foreign keys
            tenant_profile_data = self.tenant_profile_cache.get(customer_code)
            if not tenant_profile_data:
                # Log first few missing tenant profiles at INFO level
                if not hasattr(self, '_missing_tenant_log_count'):
                    self._missing_tenant_log_count = 0
                if self._missing_tenant_log_count < 5:
                    logger.info(f"Missing tenant_profile for Customer_Code: {customer_code}, Tenant_Code: {tenant_code}")
                    self._missing_tenant_log_count += 1
                else:
                    logger.debug(f"Missing tenant_profile for Customer_Code: {customer_code}")
                self.stats['skipped_missing_tenant'] += 1
                return (None, 'Missing tenant_profile')
            
            tenant_profile_id = tenant_profile_data['tenant_profile_id']
            if not tenant_profile_id or tenant_profile_id == 0:
                logger.debug(f"Invalid tenant_profile_id for Customer_Code: {customer_code}")
                self.stats['skipped_invalid_tenant_id'] += 1
                return (None, 'Invalid tenant_profile_id')
            
            property_data = self.property_cache.get(property_code)
            if not property_data:
                # Log first few missing properties at INFO level
                if not hasattr(self, '_missing_property_log_count'):
                    self._missing_property_log_count = 0
                if self._missing_property_log_count < 5:
                    logger.info(f"Missing property for Property_Code: {property_code}, Tenant_Code: {tenant_code}")
                    self._missing_property_log_count += 1
                else:
                    logger.debug(f"Missing property for Property_Code: {property_code}")
                self.stats['skipped_missing_property'] += 1
                return (None, 'Missing property')
            
            property_id = property_data['property_id']
            
            # Get brand_id from brand_map (optional - can be NULL)
            brand_id_pms = self.parse_int(row.get('Brand_id', '0'))
            brand_id = None
            
            if brand_id_pms and brand_id_pms != 0:
                brand_key = (brand_id_pms, tenant_profile_id)
                brand_id = brand_map.get(brand_key)
                if not brand_id:
                    # Brand not found in map - might be missing from extraction
                    # Try to find existing brand by pms_brand_code
                    brand_code = row.get('Brand_Code', '').strip()
                    if brand_code:
                        existing_brand_id = self.brand_cache.get(brand_code)
                        if existing_brand_id:
                            brand_id = existing_brand_id
                        else:
                            logger.debug(f"Brand not found for Brand_id: {brand_id_pms}, Brand_Code: {brand_code}, Tenant_Code: {tenant_code}")
                    else:
                        logger.debug(f"Brand not found and no Brand_Code for Tenant_Code: {tenant_code}")
            else:
                # Brand_id is 0 or missing - allow NULL brand_id
                logger.debug(f"Brand_id is 0 or missing for Tenant_Code: {tenant_code}, allowing NULL brand_id")
            
            # Parse dates - use COALESCE logic
            dt_lease_from = self.parse_date(row.get('DTLEASEFROM', ''))
            start_date = self.parse_date(row.get('Start_Date', ''))
            final_start_date = dt_lease_from or start_date
            
            dt_lease_to = self.parse_date(row.get('DTLEASETO', ''))
            end_date = self.parse_date(row.get('End_Date', ''))
            final_end_date = dt_lease_to or end_date
            
            # Map contract status
            contract_status = row.get('Contract_Status', '').strip()
            process_status_id, tenant_display_status, admin_display_status = self.map_contract_status(
                contract_status, final_end_date
            )
            
            # Build lease_brand_mall string
            brand_name = row.get('Brand_Name', '').strip().replace("'", "")
            marketing_name = property_data['marketing_name'].replace("'", "")
            company_name = tenant_profile_data['company_name'].replace("'", "")
            brand_name_ar = row.get('Brand_Name', '').strip().replace("'", "")  # Assuming same as brand_name if not provided
            marketing_name_ar = property_data['marketing_name_ar'].replace("'", "")
            company_name_ar = tenant_profile_data['company_name_ar'].replace("'", "")
            
            lease_brand_mall = f"{tenant_code}-{brand_name}-{marketing_name}-{company_name}-{brand_name_ar}-{marketing_name_ar}-{company_name_ar}"
            
            # Convert ejar_flag
            ejar_flag_str = row.get('Ejar_Flag', '').strip().lower()
            ejar_flag = ejar_flag_str == 'yes'
            
            # Store unit_code for post-processing
            if unit_code:
                self.unit_codes_by_tenant[tenant_code].add(unit_code)
            
            # Build transformed row
            transformed = {
                'tenant_profile_id': tenant_profile_id,
                'lease_type': row.get('Lease_Type', '').strip() or None,
                'brand_id': brand_id,
                'start_date': final_start_date,
                'end_date': final_end_date,
                'free_period': self.parse_int(row.get('Free_Period_Days', '0')),
                'property_id': property_id,
                'sales_report_frequency': row.get('Sales_Report_Freq', '').strip().upper() or None,
                'contract_status': contract_status or None,
                'pms': 'YARDI',
                'lease_status': 'CURRENT',
                'pms_tid': row.get('TID', '').strip() or None,
                'pms_tenant_code': tenant_code,
                'pms_created_at': self.parse_date(row.get('CreatedDate', '')),
                'pms_last_modified_at': self.parse_date(row.get('LastModifiedDate', '')),
                'pms_attachment_date': self.parse_date(row.get('Attachment_Date', '')),
                'move_in_date': self.parse_date(row.get('MoveInDate', '')),
                'lease_brand_mall': lease_brand_mall,
                'pms_hmy': self.parse_int(row.get('AMID', '0')),
                'pms_billing_frequency': row.get('BillingFrequency', '').strip() or None,
                'contracted_area': self.parse_decimal(row.get('ContractArea', '0')),
                'rent_per_month': self.parse_decimal(row.get('RentPerMonth', '0')),
                'rent_per_year': self.parse_decimal(row.get('RentPeryear', '0')),
                'contract_term': self.parse_int(row.get('ContractTerm', '0')),
                'created_at': datetime.now(),
                'process_status_id': process_status_id,
                'tenant_display_status': tenant_display_status,
                'admin_display_status': admin_display_status,
                'company_name': tenant_profile_data['company_name'],
                'company_name_ar': tenant_profile_data['company_name_ar'],
                'ejar_flag': ejar_flag,
                'actual_shop_handover_date': self.parse_date(row.get('ActualShopHandoverDate', '')),
                'planned_shop_handover_date': self.parse_date(row.get('PlannedShopHandoverDate', '')),
                'fitout_completion_date': self.parse_date(row.get('FitoutCompletionDate', '')),
                'lease_avg_budget': self.parse_decimal(row.get('LeaseAvgBudget', '0')),
                'shop_trading_date': self.parse_date(row.get('Shop_Trading_Date', ''))
            }
            
            return (transformed, None)  # Return tuple: (result, skip_reason)
            
        except Exception as e:
            logger.error(f"Error transforming row: {e}")
            logger.debug(f"Problematic row: {row}")
            return (None, f'Error: {str(e)}')
    
    def deduplicate_leases(self, rows: List[Dict]) -> List[Dict]:
        """
        Deduplicate leases by Tenant_Code, keeping record with highest AMID (pms_hmy).
        """
        grouped = defaultdict(list)
        
        for row in rows:
            tenant_code = row.get('Tenant_Code', '').strip()
            if tenant_code:
                grouped[tenant_code].append(row)
        
        deduplicated = []
        for tenant_code, group_rows in grouped.items():
            # Sort by AMID descending, take first
            sorted_rows = sorted(
                group_rows,
                key=lambda r: int(r.get('AMID', 0) or 0),
                reverse=True
            )
            deduplicated.append(sorted_rows[0])
        
        logger.info(f"Deduplicated {len(rows)} rows to {len(deduplicated)} unique leases")
        return deduplicated
    
    def batch_insert_upsert(self, rows_data: list) -> Tuple[int, int]:
        """
        Batch insert rows with UPSERT logic.
        """
        if not rows_data:
            return 0, 0
        
        try:
            columns = [
                'tenant_profile_id', 'lease_type', 'brand_id', 'start_date', 'end_date',
                'free_period', 'property_id', 'sales_report_frequency', 'contract_status',
                'pms', 'lease_status', 'pms_tid', 'pms_tenant_code', 'pms_created_at',
                'pms_last_modified_at', 'pms_attachment_date', 'move_in_date',
                'lease_brand_mall', 'pms_hmy', 'pms_billing_frequency', 'contracted_area',
                'rent_per_month', 'rent_per_year', 'contract_term', 'created_at',
                'process_status_id', 'tenant_display_status', 'admin_display_status',
                'company_name', 'company_name_ar', 'ejar_flag', 'actual_shop_handover_date',
                'planned_shop_handover_date', 'fitout_completion_date', 'lease_avg_budget',
                'shop_trading_date'
            ]
            
            values = [tuple(row[col] for col in columns) for row in rows_data]
            
            upsert_sql = """
                INSERT INTO cenomi.leases (
                    tenant_profile_id, lease_type, brand_id, start_date, end_date,
                    free_period, property_id, sales_report_frequency, contract_status,
                    pms, lease_status, pms_tid, pms_tenant_code, pms_created_at,
                    pms_last_modified_at, pms_attachment_date, move_in_date,
                    lease_brand_mall, pms_hmy, pms_billing_frequency, contracted_area,
                    rent_per_month, rent_per_year, contract_term, created_at,
                    process_status_id, tenant_display_status, admin_display_status,
                    company_name, company_name_ar, ejar_flag, actual_shop_handover_date,
                    planned_shop_handover_date, fitout_completion_date, lease_avg_budget,
                    shop_trading_date
                ) VALUES %s
                ON CONFLICT (pms_tenant_code) 
                DO UPDATE SET
                    lease_type = EXCLUDED.lease_type,
                    start_date = EXCLUDED.start_date,
                    end_date = EXCLUDED.end_date,
                    free_period = EXCLUDED.free_period,
                    sales_report_frequency = EXCLUDED.sales_report_frequency,
                    contract_status = EXCLUDED.contract_status,
                    lease_status = EXCLUDED.lease_status,
                    pms_tid = EXCLUDED.pms_tid,
                    pms_created_at = EXCLUDED.pms_created_at,
                    pms_last_modified_at = EXCLUDED.pms_last_modified_at,
                    pms_attachment_date = EXCLUDED.pms_attachment_date,
                    move_in_date = EXCLUDED.move_in_date,
                    lease_brand_mall = EXCLUDED.lease_brand_mall,
                    pms_hmy = EXCLUDED.pms_hmy,
                    pms_billing_frequency = EXCLUDED.pms_billing_frequency,
                    contracted_area = EXCLUDED.contracted_area,
                    rent_per_month = EXCLUDED.rent_per_month,
                    rent_per_year = EXCLUDED.rent_per_year,
                    contract_term = EXCLUDED.contract_term,
                    process_status_id = EXCLUDED.process_status_id,
                    tenant_display_status = EXCLUDED.tenant_display_status,
                    admin_display_status = EXCLUDED.admin_display_status,
                    company_name = EXCLUDED.company_name,
                    company_name_ar = EXCLUDED.company_name_ar,
                    ejar_flag = EXCLUDED.ejar_flag,
                    actual_shop_handover_date = EXCLUDED.actual_shop_handover_date,
                    planned_shop_handover_date = EXCLUDED.planned_shop_handover_date,
                    fitout_completion_date = EXCLUDED.fitout_completion_date,
                    lease_avg_budget = EXCLUDED.lease_avg_budget,
                    shop_trading_date = EXCLUDED.shop_trading_date
                WHERE EXCLUDED.pms_last_modified_at IS NOT NULL
                  AND (
                      EXCLUDED.pms_last_modified_at > cenomi.leases.pms_last_modified_at
                      OR cenomi.leases.pms_last_modified_at IS NULL
                  )
                  -- Note: Only updates if CSV has pms_last_modified_at and it's newer
                  -- Preserves: tenant_profile_id, brand_id, property_id, created_at
                RETURNING lease_id, pms_tenant_code
            """
            
            extras.execute_values(self.cursor, upsert_sql, values, page_size=len(values))
            
            # Get lease_id mappings by querying the leases table
            tenant_codes = [row['pms_tenant_code'] for row in rows_data]
            if tenant_codes:
                self.cursor.execute("""
                    SELECT lease_id, pms_tenant_code
                    FROM cenomi.leases
                    WHERE pms_tenant_code = ANY(%s)
                """, (tenant_codes,))
                results = self.cursor.fetchall()
                for lease_id, pms_tenant_code in results:
                    self.lease_map[pms_tenant_code] = lease_id
            
            return len(rows_data), 0
            
        except Exception as e:
            logger.error(f"Batch upsert failed: {e}")
            return 0, len(rows_data)
    
    def update_unit_codes(self):
        """Update pms_unit_codes array for each lease."""
        logger.info("Updating pms_unit_codes arrays...")
        
        updated_count = 0
        for tenant_code, unit_codes_set in self.unit_codes_by_tenant.items():
            if not unit_codes_set:
                continue
            
            unit_codes_list = list(unit_codes_set)
            
            try:
                update_sql = """
                    UPDATE cenomi.leases 
                    SET pms_unit_codes = %s
                    WHERE pms_tenant_code = %s
                """
                self.cursor.execute(update_sql, (unit_codes_list, tenant_code))
                updated_count += 1
            except Exception as e:
                logger.error(f"Failed to update unit codes for {tenant_code}: {e}")
                raise
        
        logger.info(f"Updated pms_unit_codes for {updated_count} leases")
    
    def update_gross_values(self):
        """Calculate and update gross_leasable_area and gross_budget for each lease."""
        logger.info("Updating gross values...")
        
        updated_count = 0
        for tenant_code, unit_codes_set in self.unit_codes_by_tenant.items():
            if not unit_codes_set:
                continue
            
            lease_id = self.lease_map.get(tenant_code)
            if not lease_id:
                continue
            
            # Get property_id for this lease
            self.cursor.execute("""
                SELECT property_id FROM cenomi.leases WHERE lease_id = %s
            """, (lease_id,))
            result = self.cursor.fetchone()
            if not result:
                continue
            
            property_id = result[0]
            
            # Calculate gross values from units
            unit_codes_list = list(unit_codes_set)
            gross_area = Decimal('0')
            gross_budget = Decimal('0')
            
            for unit_code in unit_codes_list:
                key = (unit_code, property_id)
                unit_data = self.unit_cache.get(key)
                if unit_data:
                    gross_area += unit_data['area']
                    gross_budget += unit_data['market_rent']
            
            try:
                update_sql = """
                    UPDATE cenomi.leases
                    SET 
                        gross_leasable_area = %s,
                        gross_budget = %s
                    WHERE lease_id = %s
                """
                self.cursor.execute(update_sql, (gross_area, gross_budget, lease_id))
                updated_count += 1
            except Exception as e:
                logger.error(f"Failed to update gross values for {tenant_code}: {e}")
                raise
        
        logger.info(f"Updated gross values for {updated_count} leases")
    
    def update_tenant_profiles_prospective(self):
        """Update tenant_profiles.prospective = FALSE for activated leases."""
        logger.info("Updating tenant_profiles.prospective flag...")
        
        try:
            update_sql = """
                UPDATE cenomi.tenant_profiles tp
                SET prospective = FALSE
                FROM cenomi.leases l
                WHERE tp.tenant_profile_id = l.tenant_profile_id
                  AND l.contract_status = 'Activated'
            """
            self.cursor.execute(update_sql)
            updated_count = self.cursor.rowcount
            logger.info(f"Updated prospective flag for {updated_count} tenant profiles")
        except Exception as e:
            logger.error(f"Failed to update prospective flag: {e}")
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
            logger.info("Deduplicating leases...")
            deduplicated_rows = self.deduplicate_leases(all_rows)
            
            # Extract and upsert brands
            logger.info("Extracting unique brands...")
            unique_brands = self.extract_unique_brands(deduplicated_rows)
            logger.info(f"Found {len(unique_brands)} unique brands")
            
            logger.info("Upserting brands...")
            brand_map = self.upsert_brands(unique_brands)
            # Don't commit here - part of main transaction
            logger.info(f"Upserted {len(brand_map)} brands")
            
            # Process leases
            progress = tqdm(total=len(deduplicated_rows), desc="Loading leases", unit="rows")
            
            row_count = 0
            batch_buffer = []
            
            for row in deduplicated_rows:
                row_count += 1
                
                try:
                    result = self.transform_row(row, brand_map)
                    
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
                    
                    # Note: We don't commit at batch boundaries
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
                        
                        logger.info(f"Processed batch at row {row_count} (will commit at end)")
                    
                    progress.update(1)
                
                except Exception as e:
                    file_stats['failed_rows'] += 1
                    self.stats['failed_rows'] += 1
                    logger.error(f"Error processing row {row_count}: {e}")
                    self.error_log.append({
                        'file': self.csv_file,
                        'row_number': row_count,
                        'tenant_code': row.get('Tenant_Code'),
                        'error': str(e)
                    })
            
            # Insert any remaining rows in buffer
            if batch_buffer:
                successful, failed = self.batch_insert_upsert(batch_buffer)
                file_stats['successful_inserts'] += successful
                self.stats['successful_inserts'] += successful
                file_stats['failed_rows'] += failed
                self.stats['failed_rows'] += failed
            
            # Don't commit here - let the main transaction handle it
            # This allows rollback if post-processing fails
            logger.info("Data load completed (will commit after post-processing)")
            
            progress.close()
            
            # Post-processing (within same transaction)
            logger.info("Starting post-processing...")
            try:
                self.update_unit_codes()
                self.update_gross_values()
                self.update_tenant_profiles_prospective()
                logger.info("Post-processing completed successfully")
            except Exception as e:
                logger.error(f"Post-processing failed: {e}")
                raise  # This will trigger rollback in main()
            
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
                logger.info(f"  - Missing tenant_profile: {self.stats['skipped_missing_tenant']:,}")
                logger.info(f"  - Missing property:        {self.stats['skipped_missing_property']:,}")
                logger.info(f"  - Invalid tenant_profile_id: {self.stats['skipped_invalid_tenant_id']:,}")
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
            logger.info(f"  - Missing tenant_profile: {self.stats['skipped_missing_tenant']:,}")
            logger.info(f"  - Missing property:        {self.stats['skipped_missing_property']:,}")
            logger.info(f"  - Invalid tenant_profile_id: {self.stats['skipped_invalid_tenant_id']:,}")
        logger.info(f"Brands upserted:       {self.stats['brands_upserted']:,}")
        logger.info("=" * 80)
        
        if self.stats['failed_rows'] > 0:
            logger.warning(f"Check lease_loader_errors.log for details on failed rows")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description='Load lease data from CSV to PostgreSQL'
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
    
    loader = LeaseLoader(
        db_url=args.db_url,
        csv_file=args.csv_file,
        batch_size=args.batch_size,
        use_tunnel=args.tunnel,
        insert_batch_size=args.insert_batch_size
    )
    
    try:
        loader.connect()
        
        # Start a transaction for safety
        logger.info("Starting transaction...")
        loader.conn.autocommit = False
        
        try:
            loader.preload_lookups()
            loader.load_data()
            
            # Final commit - only if everything succeeded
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
            with open('lease_loader_errors.log', 'w') as f:
                f.write("File,Row Number,Tenant_Code,Error\n")
                for error in loader.error_log:
                    f.write(f"{error.get('file', 'unknown')},{error['row_number']},{error.get('tenant_code', '')},{error['error']}\n")
            logger.info(f"Error log written to lease_loader_errors.log")


if __name__ == '__main__':
    main()

