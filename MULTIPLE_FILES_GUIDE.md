# Multiple CSV Files Loading Guide

## Overview

The invoice loader now supports loading multiple CSV files in a single run. Files are processed sequentially, with individual progress tracking and summaries for each file, plus an overall summary at the end.

## Default Behavior

By default, the script loads both invoice CSV files in order:
1. `data output 2.csv` (~896,579 rows)
2. `XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv` (~19,548 rows)

**Total: ~916,127 invoices**

## Usage Examples

### Load Both Files (Default)

```bash
python load_invoices.py --db-url "postgresql://user:pass@localhost:6003/cenomi"
```

This will load both files automatically.

### Load Specific Files

**Single file:**
```bash
python load_invoices.py \
  --db-url "postgresql://user:pass@localhost:6003/cenomi" \
  --csv-files "data output 2.csv"
```

**Multiple files (custom order):**
```bash
python load_invoices.py \
  --db-url "postgresql://user:pass@localhost:6003/cenomi" \
  --csv-files "XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv" "data output 2.csv"
```

**Three or more files:**
```bash
python load_invoices.py \
  --db-url "postgresql://user:pass@localhost:6003/cenomi" \
  --csv-files "file1.csv" "file2.csv" "file3.csv"
```

## Output

### During Execution

You'll see separate progress bars for each file:

```
Processing file 1/2: data output 2.csv
Total rows in this file: 896,579
File 1: Loading invoices: 100%|████████████| 896579/896579 [11:15<00:00]

================================================================================
FILE 1 SUMMARY: data output 2.csv
================================================================================
Rows in file:           896,579
Successful inserts:     896,579
Failed rows:            0
Skipped rows:           0
================================================================================

Processing file 2/2: XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv
Total rows in this file: 19,548
File 2: Loading invoices: 100%|████████████| 19548/19548 [01:25<00:00]

================================================================================
FILE 2 SUMMARY: XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv
================================================================================
Rows in file:           19,548
Successful inserts:     19,548
Failed rows:            0
Skipped rows:           0
================================================================================
```

### Final Summary

After all files are processed:

```
================================================================================
OVERALL LOAD SUMMARY
================================================================================
Files processed:        2
Total rows processed:   916,127
Successful inserts:     916,127
Failed rows:            0
Skipped rows:           0
================================================================================
```

## Error Handling

If any file fails:
- The error is logged
- Processing continues with the next file
- All errors are collected in `invoice_loader_errors.log` with the filename included

Example error log format:
```csv
File,Row Number,PMS HMY,Error
data output 2.csv,12345,700000123,Missing tenant_profile_id
XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv,456,700529070,Insert failed
```

## Benefits

1. **No Manual Intervention**: Load all files in one command
2. **Individual Tracking**: See progress and results for each file
3. **Transaction Safety**: Each file uses savepoints for safety
4. **Error Isolation**: Errors in one file don't stop processing of others
5. **Comprehensive Logging**: Know exactly which file had issues

## Expected Runtime

- **File 1** (`data output 2.csv`): ~11-12 minutes
- **File 2** (`XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv`): ~1-2 minutes
- **Total**: ~13-14 minutes

## Tips

1. **Check logs between files**: If file 1 has issues, you can cancel and fix before file 2 starts
2. **Use smaller batch size for testing**: `--batch-size 1000` for faster commits
3. **Monitor memory**: Multiple files don't increase memory usage (lookups are shared)
4. **Resume after failure**: If the script fails on file 2, just rerun with `--csv-files "XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv"`

## Advanced: Using Shell Script

Update `.env` file to specify multiple files:

```bash
CSV_FILES=data output 2.csv,XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv
```

Then run:
```bash
./run_loader.sh
```

## Questions?

- Check `invoice_loader.log` for detailed execution log
- Check `invoice_loader_errors.log` for any failed rows
- See `README.md` for complete documentation

