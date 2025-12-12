#!/usr/bin/env python3
"""
Verify that dates are saved correctly in the database
"""

import sys
import psycopg2
import argparse

def check_dates(db_url):
    """Check if dates are being saved in the database."""
    try:
        conn = psycopg2.connect(db_url)
        cursor = conn.cursor()
        
        print("=" * 80)
        print("Checking Dates in Database")
        print("=" * 80)
        
        # Check first 5 records with specific pms_hmy values
        test_hmys = [700000001, 700000008, 700000011, 700000014, 700000020]
        
        for hmy in test_hmys:
            cursor.execute("""
                SELECT 
                    pms_hmy,
                    invoice_date,
                    due_date,
                    post_date,
                    pms_created_date,
                    pms_last_modified_date
                FROM cenomi.invoices
                WHERE pms_hmy = %s
            """, (hmy,))
            
            row = cursor.fetchone()
            if row:
                pms_hmy, invoice_date, due_date, post_date, created_date, modified_date = row
                print(f"\n✓ Found HMY {pms_hmy}:")
                print(f"  invoice_date: {invoice_date}")
                print(f"  due_date: {due_date}")
                print(f"  post_date: {post_date}")
                print(f"  pms_created_date: {created_date}")
                print(f"  pms_last_modified_date: {modified_date}")
                
                # Check if all dates are NULL
                if all(d is None for d in [invoice_date, due_date, post_date, created_date, modified_date]):
                    print(f"  ⚠️  WARNING: All dates are NULL!")
            else:
                print(f"\n✗ HMY {hmy} not found in database")
        
        # Get overall statistics
        print("\n" + "=" * 80)
        print("Overall Statistics")
        print("=" * 80)
        
        cursor.execute("""
            SELECT 
                COUNT(*) as total,
                COUNT(invoice_date) as has_invoice_date,
                COUNT(due_date) as has_due_date,
                COUNT(post_date) as has_post_date,
                COUNT(pms_created_date) as has_created_date,
                COUNT(pms_last_modified_date) as has_modified_date
            FROM cenomi.invoices
        """)
        
        row = cursor.fetchone()
        total, inv_date, due, post, created, modified = row
        
        print(f"Total invoices: {total:,}")
        print(f"With invoice_date: {inv_date:,} ({inv_date*100/total if total > 0 else 0:.1f}%)")
        print(f"With due_date: {due:,} ({due*100/total if total > 0 else 0:.1f}%)")
        print(f"With post_date: {post:,} ({post*100/total if total > 0 else 0:.1f}%)")
        print(f"With pms_created_date: {created:,} ({created*100/total if total > 0 else 0:.1f}%)")
        print(f"With pms_last_modified_date: {modified:,} ({modified*100/total if total > 0 else 0:.1f}%)")
        
        print("\n" + "=" * 80)
        
        if inv_date == 0 and due == 0 and post == 0:
            print("❌ ISSUE: No dates found in database!")
            print("\nPossible causes:")
            print("1. You haven't re-run the loader after updating the CSV")
            print("2. The loader script needs to be restarted")
            print("\nSolution:")
            print("  python load_invoices.py --db-url \"your-db-url\" --files file1")
        else:
            print("✅ Dates are being saved to the database!")
        
        print("=" * 80)
        
        cursor.close()
        conn.close()
        
    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Verify dates in database')
    parser.add_argument('--db-url', required=True, help='PostgreSQL connection URL')
    args = parser.parse_args()
    
    check_dates(args.db_url)

