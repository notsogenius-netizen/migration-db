#!/usr/bin/env python3
"""
Test script to verify date parsing and database insertion
"""

import csv
import sys
from datetime import datetime

# Read first 5 rows from CSV and show date parsing
csv_file = "data output 2.csv"

print("=" * 80)
print("Testing Date Parsing from CSV")
print("=" * 80)

try:
    with open(csv_file, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        
        for i, row in enumerate(reader, 1):
            if i > 5:
                break
            
            print(f"\nRow {i}:")
            print(f"  HMY: {row.get('HMY')}")
            print(f"  Raw Invoice_Date: '{row.get('Invoice_Date')}'")
            print(f"  Raw Due_Date: '{row.get('Due_Date')}'")
            print(f"  Raw Postdate: '{row.get('Postdate')}'")
            print(f"  Raw CreatedDate: '{row.get('CreatedDate')}'")
            print(f"  Raw LastModifiedDate: '{row.get('LastModifiedDate')}'")
            
            # Try parsing
            formats = ['%Y-%m-%d %H:%M:%S', '%Y-%m-%d']
            
            for field_name, field_value in [
                ('Invoice_Date', row.get('Invoice_Date')),
                ('Due_Date', row.get('Due_Date')),
                ('Postdate', row.get('Postdate')),
                ('CreatedDate', row.get('CreatedDate')),
                ('LastModifiedDate', row.get('LastModifiedDate'))
            ]:
                parsed = None
                if field_value and field_value.strip():
                    for fmt in formats:
                        try:
                            parsed = datetime.strptime(field_value.strip(), fmt)
                            break
                        except:
                            continue
                
                if parsed:
                    print(f"  ✓ Parsed {field_name}: {parsed}")
                else:
                    print(f"  ✗ Failed to parse {field_name}")

except Exception as e:
    print(f"Error: {e}")
    sys.exit(1)

print("\n" + "=" * 80)
print("If dates show '✓ Parsed', they should save to database correctly.")
print("Run the load script with updated CSV to verify.")
print("=" * 80)

