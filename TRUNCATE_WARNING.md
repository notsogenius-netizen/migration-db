# TRUNCATE Flag - Important Warning

## What Does `--truncate` Do?

The `--truncate` flag **deletes ALL existing data** from the `cenomi.invoices` table before loading new data.

## SQL Command Executed

```sql
TRUNCATE TABLE cenomi.invoices CASCADE;
```

This:
- ✅ Deletes all rows instantly (faster than DELETE)
- ✅ Resets auto-increment sequences
- ✅ Cascades to dependent tables (if any)
- ❌ **CANNOT BE UNDONE** (no rollback after commit)

## When to Use `--truncate`

### ✅ Good Use Cases

1. **Fresh Start with Updated CSV**
   ```bash
   python load_invoices.py --db-url "..." --truncate
   ```
   Use when you have a complete, updated CSV and want to replace all data.

2. **Testing/Development**
   ```bash
   python load_invoices.py --db-url "..." --files file1 --truncate
   ```
   Safe to use in dev/test environments for clean reloads.

3. **Data Migration**
   When migrating from old system to new, truncate and load fresh data.

4. **Fixing Data Issues**
   If data is corrupted or has widespread issues, truncate and reload.

### ❌ When NOT to Use

1. **Production with Live Data**
   - Risk of data loss
   - No way to recover without backup
   - Use UPSERT instead (default behavior)

2. **Incremental Updates**
   - Don't truncate if you only want to add/update some records
   - UPSERT handles this automatically

3. **Multiple Users/Processes**
   - Other users/apps may be reading the table
   - Truncate will cause temporary data loss

4. **No Backup**
   - Never truncate without a recent backup
   - Ensure you can restore if something goes wrong

## Safety Features

### 1. Warning Messages
When you use `--truncate`, you'll see:
```
================================================================================
⚠️  TRUNCATING TABLE: cenomi.invoices
⚠️  This will DELETE ALL existing invoice data!
================================================================================
Current record count: 916,126
Executing TRUNCATE TABLE...
✓ Successfully truncated table (removed 916,126 records)
================================================================================
```

### 2. Record Count
The script shows:
- How many records existed before truncate
- Confirmation that table is empty after truncate

### 3. No Accidental Truncate
- Must explicitly pass `--truncate` flag
- Not enabled by default
- Clear warnings in logs

## Examples

### Example 1: Fresh Load with Updated Dates

You've updated all dates in your CSV and want a clean reload:

```bash
# Backup first (optional but recommended)
pg_dump -t cenomi.invoices -F c cenomi > invoices_backup.dump

# Truncate and load
python load_invoices.py \
  --db-url "postgres://postgres:postgres@localhost:6003/cenomi" \
  --truncate
```

**Result:**
- Old data deleted
- New data loaded with updated dates
- Total time: ~13 minutes for both files

### Example 2: Load Only File 1 Fresh

```bash
python load_invoices.py \
  --db-url "postgres://postgres:postgres@localhost:6003/cenomi" \
  --files file1 \
  --truncate
```

**Result:**
- Table emptied
- Only file 1 loaded (~896k rows)
- File 2 data not included

### Example 3: Testing with Small Batch

```bash
python load_invoices.py \
  --db-url "postgres://postgres:postgres@localhost:6003/cenomi" \
  --files file2 \
  --truncate \
  --batch-size 1000
```

**Result:**
- Table emptied
- Only file 2 loaded (~19k rows)
- Smaller batches for testing

## Recovery Options

### If You Accidentally Truncate

1. **From Backup:**
   ```bash
   pg_restore -d cenomi -t cenomi.invoices invoices_backup.dump
   ```

2. **Reload from CSV:**
   ```bash
   python load_invoices.py --db-url "..." --files both
   ```
   Takes ~13 minutes to reload both files.

3. **Point-in-Time Recovery (if enabled):**
   Contact your DBA to restore from WAL logs.

## Best Practices

### ✅ DO

1. **Backup before truncate:**
   ```bash
   pg_dump -t cenomi.invoices cenomi > backup_$(date +%Y%m%d_%H%M%S).sql
   ```

2. **Test in dev first:**
   ```bash
   # Test environment
   python load_invoices.py --db-url "dev-db-url" --truncate
   
   # Verify results
   python verify_dates_in_db.py --db-url "dev-db-url"
   
   # Then production
   python load_invoices.py --db-url "prod-db-url" --truncate
   ```

3. **Use during maintenance window:**
   - Schedule downtime
   - Notify users
   - Monitor the load

4. **Verify after load:**
   ```bash
   python verify_dates_in_db.py --db-url "..."
   ```

### ❌ DON'T

1. **Don't truncate production without backup**
2. **Don't truncate during business hours**
3. **Don't truncate if unsure**
4. **Don't truncate with partial data**

## Comparison: TRUNCATE vs UPSERT

| Feature | `--truncate` | Default (UPSERT) |
|---------|-------------|------------------|
| Speed | ⚡ Fastest | 🐢 Slower |
| Data Loss | ❌ All data deleted | ✅ No data lost |
| Duplicates | ✅ No duplicates | ✅ Handled automatically |
| Rollback | ❌ Cannot undo | ✅ Can rollback |
| Use Case | Fresh start | Incremental updates |
| Risk | ⚠️ High | ✅ Low |

## Verification After Truncate

After truncating and loading, verify:

### 1. Record Count
```sql
SELECT COUNT(*) FROM cenomi.invoices;
-- Expected: ~916,126 (both files)
-- Expected: ~896,579 (file1 only)
-- Expected: ~19,547 (file2 only)
```

### 2. Date Coverage
```bash
python verify_dates_in_db.py --db-url "..."
```

### 3. Sample Data
```sql
SELECT * FROM cenomi.invoices ORDER BY created_at DESC LIMIT 10;
```

### 4. Foreign Keys
```sql
SELECT 
    COUNT(*) FILTER (WHERE tenant_profile_id IS NULL) as missing_tenant,
    COUNT(*) FILTER (WHERE lease_id IS NULL) as missing_lease,
    COUNT(*) FILTER (WHERE property_id IS NULL) as missing_property
FROM cenomi.invoices;
```

## Summary

✅ **Use `--truncate` when:**
- You have a complete, updated CSV
- You want a fresh start
- You're in dev/test environment
- You have a backup

❌ **Don't use `--truncate` when:**
- You only want to update some records
- You're in production without backup
- You're unsure about the data
- Other processes are using the table

🔒 **Always:**
- Backup before truncate
- Test in dev first
- Verify after load
- Document what you did

The default UPSERT behavior is safer for most use cases. Only use `--truncate` when you specifically need a clean slate.

