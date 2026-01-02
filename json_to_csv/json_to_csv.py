#!/usr/bin/env python3
"""
JSON to CSV Converter
Converts an array of objects (JSON) to a CSV file.
Uses the first object's keys as column headers.
"""

import json
import csv
import sys
import argparse
from pathlib import Path
from typing import List, Dict, Any


def json_array_to_csv(json_data: List[Dict[str, Any]], output_file: str, encoding: str = 'utf-8'):
    """
    Convert an array of objects to CSV file.
    
    Args:
        json_data: List of dictionaries (all should have the same structure)
        output_file: Path to output CSV file
        encoding: File encoding (default: utf-8)
    """
    if not json_data:
        print("Warning: Empty array provided. Creating empty CSV file.")
        with open(output_file, 'w', newline='', encoding=encoding) as f:
            f.write('')  # Create empty file
        return
    
    # Get column names from the first object
    first_object = json_data[0]
    fieldnames = list(first_object.keys())
    
    # Write CSV file
    with open(output_file, 'w', newline='', encoding=encoding) as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        
        for obj in json_data:
            # Ensure all objects have the same keys (fill missing with None)
            row = {key: obj.get(key, None) for key in fieldnames}
            writer.writerow(row)
    
    print(f"✓ Successfully created CSV file: {output_file}")
    print(f"  - Rows written: {len(json_data):,}")
    print(f"  - Columns: {len(fieldnames)} ({', '.join(fieldnames[:5])}{'...' if len(fieldnames) > 5 else ''})")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description='Convert JSON array of objects to CSV file',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # From file
  python json_to_csv.py --input data.json --output data.csv
  
  # From stdin
  cat data.json | python json_to_csv.py --output data.csv
  
  # With custom encoding
  python json_to_csv.py --input data.json --output data.csv --encoding utf-8-sig
        """
    )
    
    parser.add_argument(
        '--input',
        '-i',
        type=str,
        help='Input JSON file path (if not provided, reads from stdin)'
    )
    parser.add_argument(
        '--output',
        '-o',
        type=str,
        required=True,
        help='Output CSV file path'
    )
    parser.add_argument(
        '--encoding',
        '-e',
        type=str,
        default='utf-8',
        help='File encoding (default: utf-8, use utf-8-sig for BOM)'
    )
    
    args = parser.parse_args()
    
    try:
        # Read JSON data
        if args.input:
            # Check if file exists
            if not Path(args.input).exists():
                print(f"Error: File not found: {args.input}", file=sys.stderr)
                sys.exit(1)
            
            # Get file size for progress info
            file_size = Path(args.input).stat().st_size
            file_size_mb = file_size / (1024 * 1024)
            
            if file_size_mb > 100:
                print(f"Warning: Large file detected ({file_size_mb:.1f} MB). This may take a while...", file=sys.stderr)
            
            # Read from file
            print(f"Reading JSON file: {args.input} ({file_size_mb:.2f} MB)...")
            with open(args.input, 'r', encoding='utf-8') as f:
                try:
                    data = json.load(f)
                except json.JSONDecodeError as e:
                    print(f"Error: Invalid JSON at position {e.pos}: {e.msg}", file=sys.stderr)
                    print(f"  Line {e.lineno}, Column {e.colno}", file=sys.stderr)
                    if e.pos > 0:
                        # Try to show context around the error
                        f.seek(max(0, e.pos - 100))
                        context = f.read(200)
                        print(f"  Context: ...{context}...", file=sys.stderr)
                    sys.exit(1)
        else:
            # Read from stdin
            print("Reading JSON from stdin...")
            data = json.load(sys.stdin)
        
        # Validate that data is a list
        if not isinstance(data, list):
            raise ValueError("Input JSON must be an array of objects")
        
        if len(data) == 0:
            print("Warning: Empty array provided. Creating empty CSV file.")
            with open(args.output, 'w', newline='', encoding=args.encoding) as f:
                f.write('')
            return
        
        # Validate that all items are dictionaries
        non_dict_items = [i for i, item in enumerate(data) if not isinstance(item, dict)]
        if non_dict_items:
            raise ValueError(f"All items in the array must be objects/dictionaries. Found non-dict items at indices: {non_dict_items[:10]}{'...' if len(non_dict_items) > 10 else ''}")
        
        # Convert to CSV
        json_array_to_csv(data, args.output, args.encoding)
        
    except FileNotFoundError as e:
        print(f"Error: File not found: {e}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON: {e}", file=sys.stderr)
        if hasattr(e, 'pos'):
            print(f"  Error at position: {e.pos}", file=sys.stderr)
        sys.exit(1)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except MemoryError:
        print("Error: File too large to load into memory. Consider using a streaming JSON parser.", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == '__main__':
    main()

