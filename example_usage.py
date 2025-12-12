#!/usr/bin/env python3
"""
Example usage of the Invoice Loader

This script demonstrates how to use the InvoiceLoader class programmatically.
"""

import os
from load_invoices import InvoiceLoader

# Example 1: Load both CSV files
def load_with_env():
    """Load invoices using DATABASE_URL from environment."""
    db_url = os.getenv('DATABASE_URL')
    if not db_url:
        raise ValueError("DATABASE_URL environment variable not set")
    
    # Load both files in sequence
    loader = InvoiceLoader(
        db_url=db_url,
        csv_files=['data output 2.csv', 'XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv'],
        batch_size=10000
    )
    
    try:
        loader.connect()
        loader.preload_lookups()
        loader.load_data()
        loader.print_summary()
    finally:
        loader.disconnect()


# Example 2: Load single file with direct connection string
def load_with_direct_url():
    """Load invoices with direct database URL."""
    db_url = "postgresql://username:password@localhost:5432/cenomi"
    
    # Load only one file
    loader = InvoiceLoader(
        db_url=db_url,
        csv_files='data output 2.csv',  # Single file as string
        batch_size=5000  # Smaller batch size
    )
    
    try:
        loader.connect()
        loader.preload_lookups()
        loader.load_data()
        loader.print_summary()
    finally:
        loader.disconnect()


# Example 3: Load multiple files with custom error handling
def load_with_custom_error_handling():
    """Load invoices with custom error handling."""
    db_url = os.getenv('DATABASE_URL', 'postgresql://localhost/cenomi')
    
    # Load multiple files
    csv_files = [
        'data output 2.csv',
        'XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv'
    ]
    
    loader = InvoiceLoader(
        db_url=db_url,
        csv_files=csv_files,
        batch_size=10000
    )
    
    try:
        loader.connect()
        
        # Check connection
        loader.cursor.execute('SELECT version()')
        version = loader.cursor.fetchone()
        print(f"Connected to: {version[0]}")
        
        loader.preload_lookups()
        
        # Verify lookup counts
        print(f"Loaded {len(loader.tenant_profile_cache)} tenant profiles")
        print(f"Loaded {len(loader.lease_cache)} leases")
        print(f"Loaded {len(loader.property_cache)} properties")
        
        loader.load_data()
        loader.print_summary()
        
        # Check for high error rate
        if loader.stats['failed_rows'] > loader.stats['total_rows'] * 0.1:
            print("WARNING: More than 10% of rows failed!")
            
    except Exception as e:
        print(f"Error: {e}")
        raise
    finally:
        loader.disconnect()


# Example 4: Load with SSH tunnel
def load_with_ssh_tunnel():
    """Load invoices using SSH tunnel to VPC-hosted database."""
    db_url = os.getenv('DATABASE_URL')
    if not db_url:
        raise ValueError("DATABASE_URL environment variable not set")
    
    # Required environment variables for SSH tunnel:
    # SSH_HOST, SSH_USER, SSH_KEY_FILE, DB_HOST
    # Optional: SSH_PORT (default: 22), DB_PORT (default: 5432)
    
    loader = InvoiceLoader(
        db_url=db_url,
        csv_files=['data output 2.csv', 'XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv'],
        batch_size=10000,
        use_tunnel=True  # Enable SSH tunnel
    )
    
    try:
        loader.connect()
        loader.preload_lookups()
        loader.load_data()
        loader.print_summary()
    finally:
        loader.disconnect()


if __name__ == '__main__':
    # Run the example with environment variable
    # Make sure to set DATABASE_URL before running:
    # export DATABASE_URL="postgresql://username:password@host:port/database"
    
    # For SSH tunnel, also set:
    # export SSH_HOST="bastion.example.com"
    # export SSH_USER="ec2-user"
    # export SSH_KEY_FILE="/path/to/key.pem"
    # export DB_HOST="db.vpc.internal"
    # export SSH_PORT="22"  # optional
    # export DB_PORT="5432"  # optional
    
    load_with_env()
    
    # Uncomment to use SSH tunnel:
    # load_with_ssh_tunnel()

