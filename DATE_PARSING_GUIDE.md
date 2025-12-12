# Date Parsing Guide

## Issue

You updated the dates in your CSV file to proper datetime format (e.g., `2017-04-19 19:01:31`), but they weren't being saved to the database.

## Root Cause

The original script had limited date format support and was checking for invalid date indicators that might have been too strict.

## Solution Implemented

### 1. Enhanced Date Parser

Updated `parse_date()` function to support multiple date formats:

```python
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
```

### 2. Invalid Date Handling

The parser now properly skips only truly invalid dates:
- Empty strings
- `00:00.0`, `0:00:00`, `00:00:00` (invalid time indicators)

Valid dates like `2017-03-01 0:00:00` are now correctly parsed (the `0:00:00` is midnight, not invalid).

### 3. Date Validation

Added validation to ensure dates are in a reasonable range (1900-2100).

### 4. Debug Logging

Added logging for the first 5 rows to help diagnose date parsing issues.

## Testing Your Dates

### Step 1: Test CSV Parsing

Run the test script to verify dates can be read from your CSV:

```bash
python test_date_parsing.py
```

**Expected Output:**
```
Row 1:
  HMY: 700000001
  ✓ Parsed Invoice_Date: 2017-04-19 19:01:31
  ✓ Parsed Due_Date: 2008-08-03 00:00:00
  ✓ Parsed Postdate: 2017-03-01 00:00:00
  ✓ Parsed CreatedDate: 2017-04-19 08:44:11
  ✓ Parsed LastModifiedDate: 2017-04-21 23:23:17
```

If you see ✓ for all dates, the parsing is working correctly.

### Step 2: Load Data

Run the loader to insert/update records with the new dates:

```bash
python load_invoices.py \
  --db-url "postgres://postgres:postgres@localhost:6003/cenomi" \
  --files file1
```

The first 5 rows will show detailed date parsing logs:

```
Row 1 date parsing:
  Invoice_Date: '2017-04-19 19:01:31' -> 2017-04-19 19:01:31
  Due_Date: '2008-08-03 0:00:00' -> 2008-08-03 00:00:00
  ...
```

### Step 3: Verify Database

Check that dates are actually saved in the database:

```bash
python verify_dates_in_db.py \
  --db-url "postgres://postgres:postgres@localhost:6003/cenomi"
```

**Expected Output:**
```
✓ Found HMY 700000001:
  invoice_date: 2017-04-19 19:01:31
  due_date: 2008-08-03 00:00:00
  post_date: 2017-03-01 00:00:00
  pms_created_date: 2017-04-19 08:44:11
  pms_last_modified_date: 2017-04-21 23:23:17

Overall Statistics:
Total invoices: 896,579
With invoice_date: 896,579 (100.0%)
With due_date: 896,579 (100.0%)
...
```

## Troubleshooting

### Issue: Dates still NULL in database

**Possible Causes:**

1. **Haven't re-run the loader after updating CSV**
   - Solution: Run `python load_invoices.py --db-url "..." --files file1`

2. **UPSERT keeping old records**
   - If database records have newer `pms_last_modified_date`, they won't be updated
   - Solution: Check which dates are newer (CSV vs DB)

3. **CSV file not actually updated**
   - Solution: Open CSV in text editor and verify dates look like `2017-04-19 19:01:31`

### Issue: Some dates parse, others don't

**Check the format:**
```bash
python test_date_parsing.py
```

Look for ✗ (failed) entries and check the format of those dates.

**Common issues:**
- Mixed date formats in same CSV
- Extra whitespace
- Invalid dates (e.g., February 30th)

### Issue: Dates are in wrong timezone

The script parses dates as-is without timezone conversion. If you need timezone handling:

1. Ensure CSV dates are in the correct timezone
2. Or modify the parser to add timezone info:

```python
from datetime import timezone
parsed_date = datetime.strptime(date_str, fmt).replace(tzinfo=timezone.utc)
```

## SQL Queries for Verification

### Check specific records
```sql
SELECT 
    pms_hmy,
    invoice_date,
    due_date,
    post_date,
    pms_created_date,
    pms_last_modified_date
FROM cenomi.invoices
WHERE pms_hmy IN (700000001, 700000008, 700000011)
ORDER BY pms_hmy;
```

### Check date coverage
```sql
SELECT 
    COUNT(*) as total,
    COUNT(invoice_date) as has_invoice_date,
    COUNT(due_date) as has_due_date,
    COUNT(post_date) as has_post_date,
    COUNT(pms_created_date) as has_created_date,
    COUNT(pms_last_modified_date) as has_modified_date
FROM cenomi.invoices;
```

### Find records with NULL dates
```sql
SELECT pms_hmy, invoice_date, due_date, post_date
FROM cenomi.invoices
WHERE invoice_date IS NULL 
   OR due_date IS NULL 
   OR post_date IS NULL
LIMIT 10;
```

### Check date ranges
```sql
SELECT 
    MIN(invoice_date) as earliest_invoice,
    MAX(invoice_date) as latest_invoice,
    MIN(pms_created_date) as earliest_created,
    MAX(pms_created_date) as latest_created
FROM cenomi.invoices
WHERE invoice_date IS NOT NULL;
```

## Date Format Reference

### Supported Formats

| Format | Example | Description |
|--------|---------|-------------|
| `%Y-%m-%d %H:%M:%S` | `2017-04-19 19:01:31` | ISO format with time |
| `%Y-%m-%d %H:%M:%S.%f` | `2017-04-19 19:01:31.123` | With milliseconds |
| `%Y-%m-%d` | `2017-04-19` | Date only |
| `%m/%d/%Y %H:%M:%S` | `04/19/2017 19:01:31` | US format with time |
| `%m/%d/%Y` | `04/19/2017` | US format date only |
| `%d/%m/%Y %H:%M:%S` | `19/04/2017 19:01:31` | European format |
| `%d/%m/%Y` | `19/04/2017` | European date only |
| `%Y/%m/%d` | `2017/04/19` | Alternative ISO |

### Your CSV Format

Based on your sample:
```csv
HMY,BatchId,Invoice_ID,...,Invoice_Date,Postdate,Due_Date,...,CreatedDate,LastModifiedDate
700000001,4,173,...,2017-04-19 19:01:31,2017-03-01 0:00:00,2008-08-03 0:00:00,...,2017-04-19 8:44:11,2017-04-21 23:23:17
```

Format: `%Y-%m-%d %H:%M:%S` (ISO 8601 with time)

## Summary

✅ **Date parser updated** - Now supports your datetime format  
✅ **Test scripts created** - Easy verification of parsing and database  
✅ **Debug logging added** - First 5 rows show detailed date parsing  
✅ **UPSERT compatible** - Dates update when CSV has newer `pms_last_modified_date`  

**Next Steps:**
1. Run `python test_date_parsing.py` to verify CSV parsing
2. Run `python load_invoices.py --db-url "..." --files file1` to load data
3. Run `python verify_dates_in_db.py --db-url "..."` to confirm dates in DB

