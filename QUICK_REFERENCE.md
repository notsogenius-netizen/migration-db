# Invoice Loader - Quick Reference Card

## Basic Commands

### Load Both Files (Handles Duplicates Automatically)
```bash
python load_invoices.py --db-url "postgresql://user:pass@host:port/cenomi"
```

### Load Only File 1 (data output 2.csv - ~896k rows)
```bash
python load_invoices.py --db-url "postgresql://user:pass@host:port/cenomi" --files file1
```

### Load Only File 2 (XX_CC_TP_CustomerInvoice_V1 - ~19k rows)
```bash
python load_invoices.py --db-url "postgresql://user:pass@host:port/cenomi" --files file2
```

### ⚠️ TRUNCATE and Fresh Load (Delete All Existing Data)
```bash
python load_invoices.py \
  --db-url "postgresql://user:pass@host:port/cenomi" \
  --truncate
```
**WARNING**: This deletes ALL existing invoice data before loading!

## 🎯 Duplicate Handling (UPSERT)

**Safe to run multiple times!** The script automatically:
- Inserts new records (new `pms_hmy` values)
- Updates existing records if CSV has newer `pms_last_modified_date`
- Skips records if database already has newer or equal version

## Common Use Cases

### Testing (small batch size for faster commits)
```bash
python load_invoices.py \
  --db-url "postgresql://user:pass@localhost:6003/cenomi" \
  --files file2 \
  --batch-size 1000
```

### Resume After Failure (if file 1 succeeded, only load file 2)
```bash
python load_invoices.py \
  --db-url "postgresql://user:pass@localhost:6003/cenomi" \
  --files file2
```

### Load Custom CSV
```bash
python load_invoices.py \
  --db-url "postgresql://user:pass@localhost:6003/cenomi" \
  --csv-files "my_invoice_file.csv"
```

## Parameters

| Parameter | Options | Default | Description |
|-----------|---------|---------|-------------|
| `--db-url` | Connection string | Required | PostgreSQL connection URL |
| `--files` | `file1`, `file2`, `both` | `both` | Which predefined file(s) to load |
| `--csv-files` | File path(s) | None | Custom CSV file(s) - overrides `--files` |
| `--batch-size` | Number | 10000 | Rows per savepoint/commit |
| `--truncate` | Flag | False | ⚠️ Delete all data before loading |

## File Names

- **File 1**: `data output 2.csv` (896,579 rows, ~11 min)
- **File 2**: `XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv` (19,548 rows, ~1-2 min)

## Expected Runtime

| Files | Rows | Time |
|-------|------|------|
| Both | ~916k | ~13 min |
| File 1 only | ~896k | ~11 min |
| File 2 only | ~19k | ~1-2 min |

## Output Files

- `invoice_loader.log` - Complete execution log
- `invoice_loader_errors.log` - Failed rows (if any)

## Verification Queries

```sql
-- Check total loaded
SELECT COUNT(*) FROM cenomi.invoices;

-- Check for missing foreign keys
SELECT 
    COUNT(*) FILTER (WHERE tenant_profile_id IS NULL) as missing_tenant,
    COUNT(*) FILTER (WHERE lease_id IS NULL) as missing_lease,
    COUNT(*) FILTER (WHERE property_id IS NULL) as missing_property
FROM cenomi.invoices;

-- Check latest inserts
SELECT * FROM cenomi.invoices ORDER BY created_at DESC LIMIT 10;
```

## Troubleshooting

### Connection Error
```
ERROR: could not translate host name "db" to address
```
**Fix**: Check database host/port in connection URL

### Schema Error
```
ERROR: relation "tenant_profiles" does not exist
```
**Fix**: Ensure tables exist in `cenomi` schema

### Transaction Aborted
```
ERROR: current transaction is aborted
```
**Fix**: Now handled automatically with savepoint rollback

### All Rows Failed
- Check `invoice_loader_errors.log` for specific errors
- Verify foreign key tables are populated
- Run with `--files file2` if file1 succeeded

## Tips

1. **Test first**: Use `--files file2 --batch-size 1000` for quick testing
2. **Resume on failure**: If file 1 succeeds but file 2 fails, use `--files file2`
3. **Monitor logs**: Use `tail -f invoice_loader.log` in another terminal
4. **Check errors**: Review `invoice_loader_errors.log` after completion
5. **Verify data**: Run SQL queries to confirm data loaded correctly

