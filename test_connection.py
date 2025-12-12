#!/usr/bin/env python3
"""
Database Connection Test Script
Tests connection to PostgreSQL database with optional SSH tunnel support.
Reads configuration from .env file.
"""

import os
import sys
import psycopg2
from dotenv import load_dotenv
from sshtunnel import SSHTunnelForwarder

# Load environment variables from .env file
load_dotenv()

def test_connection():
    """Test database connection with optional SSH tunnel."""
    
    # Get configuration from environment
    db_url = os.getenv('DATABASE_URL')
    use_tunnel = os.getenv('USE_TUNNEL', 'false').lower() == 'true'
    
    if not db_url:
        print("❌ Error: DATABASE_URL not found in .env file")
        sys.exit(1)
    
    print("=" * 60)
    print("Database Connection Test")
    print("=" * 60)
    print(f"Database URL: {db_url.split('@')[0]}@***")  # Hide password
    print(f"SSH Tunnel: {'ENABLED' if use_tunnel else 'DISABLED'}")
    print()
    
    tunnel = None
    conn = None
    
    try:
        # Setup SSH tunnel if enabled
        if use_tunnel:
            print("Setting up SSH tunnel...")
            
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
                print(f"❌ Missing required environment variables: {', '.join(missing)}")
                sys.exit(1)
            
            # Verify SSH key file exists
            if not os.path.exists(ssh_key_file):
                print(f"❌ SSH key file not found: {ssh_key_file}")
                sys.exit(1)
            
            print(f"   SSH: {ssh_user}@{ssh_host}:{ssh_port}")
            print(f"   Target DB: {db_host}:{db_port}")
            
            # Create and start tunnel
            tunnel = SSHTunnelForwarder(
                (ssh_host, ssh_port),
                ssh_username=ssh_user,
                ssh_pkey=ssh_key_file,
                remote_bind_address=(db_host, db_port),
                local_bind_address=('127.0.0.1', 0)
            )
            
            tunnel.start()
            print(f"✓ SSH tunnel established on local port {tunnel.local_bind_port}")
            
            # Modify database URL to use tunnel
            import re
            url_pattern = r'postgresql://([^@]+@)?([^:/]+)(:\d+)?(/.*)?'
            match = re.match(url_pattern, db_url)
            
            if match:
                credentials = match.group(1) or ''
                path = match.group(4) or '/postgres'
                db_url = f'postgresql://{credentials}127.0.0.1:{tunnel.local_bind_port}{path}'
        
        # Connect to database
        print()
        print("Connecting to database...")
        conn = psycopg2.connect(db_url)
        cursor = conn.cursor()
        
        print("✓ Database connection established")
        print()
        
        # Test queries
        print("Running test queries...")
        print("-" * 60)
        
        # Get PostgreSQL version
        cursor.execute("SELECT version();")
        version = cursor.fetchone()[0]
        print(f"PostgreSQL Version:")
        print(f"  {version.split(',')[0]}")
        print()
        
        # Get current database
        cursor.execute("SELECT current_database();")
        current_db = cursor.fetchone()[0]
        print(f"Current Database: {current_db}")
        print()
        
        # Check if cenomi schema exists
        cursor.execute("""
            SELECT schema_name 
            FROM information_schema.schemata 
            WHERE schema_name = 'cenomi';
        """)
        schema_exists = cursor.fetchone() is not None
        print(f"Schema 'cenomi': {'✓ EXISTS' if schema_exists else '❌ NOT FOUND'}")
        
        if schema_exists:
            # Check tables
            cursor.execute("""
                SELECT table_name 
                FROM information_schema.tables 
                WHERE table_schema = 'cenomi' 
                ORDER BY table_name;
            """)
            tables = cursor.fetchall()
            print(f"Tables in 'cenomi' schema: {len(tables)}")
            
            # Check specific required tables
            required_tables = ['invoices', 'tenant_profiles', 'leases', 'properties']
            for table in required_tables:
                cursor.execute(f"""
                    SELECT COUNT(*) 
                    FROM information_schema.tables 
                    WHERE table_schema = 'cenomi' 
                    AND table_name = '{table}';
                """)
                exists = cursor.fetchone()[0] > 0
                
                if exists:
                    cursor.execute(f"SELECT COUNT(*) FROM cenomi.{table};")
                    count = cursor.fetchone()[0]
                    print(f"  ✓ {table}: {count:,} rows")
                else:
                    print(f"  ❌ {table}: NOT FOUND")
        
        print()
        print("=" * 60)
        print("✓ Connection test successful!")
        print("=" * 60)
        
        cursor.close()
        
    except Exception as e:
        print()
        print("=" * 60)
        print("❌ Connection test failed!")
        print("=" * 60)
        print(f"Error: {e}")
        sys.exit(1)
        
    finally:
        # Cleanup
        if conn:
            conn.close()
            print("Database connection closed")
        
        if tunnel:
            tunnel.stop()
            print("SSH tunnel closed")


if __name__ == '__main__':
    test_connection()

