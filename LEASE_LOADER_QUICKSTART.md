# Lease Data Loader - Quick Start Guide

This guide will walk you through loading lease data into the PostgreSQL database. All required CSV files are located in the `lease_data/` folder.

## Prerequisites

1. **Activate your virtual environment:**
   ```bash
   source venv/bin/activate
   ```

2. **Prepare your database connection URL:**
   - Format: `postgresql://username:password@host:port/database`
   - Example: `postgresql://postgres:postgres@localhost:6003/cenomi`

## Important: Execution Order

**You must run the loaders in this exact order** because each step depends on the previous one:

1. **Step 1:** Load Tenant Profiles (required for leases)
2. **Step 2:** Load Leases (requires tenant profiles)
3. **Step 3:** Load Leased Units (requires activated leases)
4. **Step 4:** Load Amendments (updates leases with amendment information)

---

## Step 1: Load Tenant Profiles

Tenant profiles must be loaded first, as leases reference tenant profiles.

**Command:**
```bash
python3 load_tenant_profiles.py \
  --db-url "postgresql://postgres:postgres@localhost:6003/cenomi" \
  --csv-file "lease_data/tenant_profile.csv"
```

**What it does:**
- Loads tenant profile data from `lease_data/tenant_profile.csv`
- Creates records in `cenomi.tenant_profiles` table
- Uses UPSERT logic: updates existing records if `LastModifiedDate` is newer

**Options:**
- `--db-url` (required): Your PostgreSQL connection URL
- `--csv-file` (required): Path to tenant profile CSV file
- `--batch-size` (optional): Rows per commit (default: 10000)
- `--insert-batch-size` (optional): Rows per batch insert (default: 1000)
- `--truncate` (optional): ⚠️ **WARNING** - Deletes all existing tenant profiles before loading
- `--tunnel` (optional): Use SSH tunnel (omit for local connections)

**Expected Output:**
```
Connecting to database...
Database connection established
Preloading lookup tables...
Starting data load from lease_data/tenant_profile.csv
Total rows in file: 2,710
Loading tenant profiles: 100%|██████████| 2710/2710 [00:05<00:00, 500.00 rows/s]
OVERALL LOAD SUMMARY
Total rows processed:   2,710
Successful inserts:     2,700
Failed rows:            0
Skipped rows:            10
```

---

## Step 2: Load Leases

Loads lease data and creates brand records. Requires tenant profiles from Step 1.

**Command:**
```bash
python3 load_leases.py \
  --db-url "postgresql://postgres:postgres@localhost:6003/cenomi" \
  --csv-file "lease_data/XX_CC_TP_AmendmentOriginalDetails_V1(Sheet1).csv"
```

**What it does:**
- Loads lease data from `lease_data/XX_CC_TP_AmendmentOriginalDetails_V1(Sheet1).csv`
- Creates records in `cenomi.leases` table
- Creates/updates brand records in `cenomi.brands` table
- Uses UPSERT logic: updates existing leases if `LastModifiedDate` is newer
- Only processes leases with `contract_status = 'Activated'` for leased units

**Options:**
- `--db-url` (required): Your PostgreSQL connection URL
- `--csv-file` (required): Path to leases CSV file
- `--batch-size` (optional): Rows per commit (default: 10000)
- `--insert-batch-size` (optional): Rows per batch insert (default: 1000)
- `--truncate` (optional): ⚠️ **WARNING** - Deletes all existing leases before loading
- `--tunnel` (optional): Use SSH tunnel (omit for local connections)

**Expected Output:**
```
Connecting to database...
Database connection established
Preloading lookup tables...
Loading tenant profiles...
Loaded 2,700 tenant profiles
Loading properties...
Loaded 106 properties
Starting data load from lease_data/XX_CC_TP_AmendmentOriginalDetails_V1(Sheet1).csv
Total rows in file: 122,824
Loading leases: 100%|██████████| 122824/122824 [02:30<00:00, 815.00 rows/s]
OVERALL LOAD SUMMARY
Total rows processed:   122,824
Successful inserts:     120,000
Failed rows:            0
Skipped rows:            2,824
```

---

## Step 3: Load Leased Units

Loads leased units data. Requires activated leases from Step 2.

**Command:**
```bash
python3 load_leased_units.py \
  --db-url "postgresql://postgres:postgres@localhost:6003/cenomi" \
  --csv-file "lease_data/XX_CC_TP_LeaseAmendmentUnit_V1(Sheet1).csv"
```

**What it does:**
- Loads leased units data from `lease_data/XX_CC_TP_LeaseAmendmentUnit_V1(Sheet1).csv`
- Creates records in `cenomi.leased_units` table
- Links leases to units using `Lease_Code` and `UnitID`
- Uses UPSERT logic: updates existing records if `LastModifiedDate` is newer
- Only processes units for leases with `contract_status = 'Activated'`

**Options:**
- `--db-url` (required): Your PostgreSQL connection URL
- `--csv-file` (required): Path to leased units CSV file
- `--batch-size` (optional): Rows per commit (default: 10000)
- `--insert-batch-size` (optional): Rows per batch insert (default: 1000)
- `--truncate` (optional): ⚠️ **WARNING** - Deletes all existing leased units before loading
- `--tunnel` (optional): Use SSH tunnel (omit for local connections)

**Expected Output:**
```
Connecting to database...
Database connection established
Preloading lookup tables...
Loading activated leases...
Loaded 4,328 activated leases
Loading units...
Loaded 10,808 units
Starting data load from lease_data/XX_CC_TP_LeaseAmendmentUnit_V1(Sheet1).csv
Total rows in file: 132,394
Deduplicating leased units...
Deduplicated 132,394 rows to 43,892 unique leased units
Loading leased units: 100%|██████████| 43892/43892 [00:01<00:00, 39000.00 rows/s]
OVERALL LOAD SUMMARY
Total rows processed:   132,394
Successful inserts:     6,250
Failed rows:            0
Skipped rows:            37,642
  - Missing lease:          37,614
  - Missing unit:           28
```

---

## Step 4: Load Amendments

Loads amendment data and updates leases with latest amendment information.

**Command:**
```bash
python3 load_amendments.py \
  --db-url "postgresql://postgres:postgres@localhost:6003/cenomi" \
  --csv-file "lease_data/XX_CC_TP_AmendmentOthersDetails_V1(Sheet1).csv"
```

**What it does:**
- Loads amendment data from `lease_data/XX_CC_TP_AmendmentOthersDetails_V1(Sheet1).csv`
- Creates records in `cenomi.leased_units_amendments` table
- Uses `AMID` (Amendment ID) for UPSERT matching
- Uses UPSERT logic: updates existing records if `LastModifiedDate` is newer than `pms_last_modified_at`
- Updates leases with latest amendment information (rent, dates, etc.)
- If `AMID` is missing, creates a new record

**Options:**
- `--db-url` (required): Your PostgreSQL connection URL
- `--csv-file` (required): Path to amendments CSV file
- `--batch-size` (optional): Rows per commit (default: 10000)
- `--insert-batch-size` (optional): Rows per batch insert (default: 1000)
- `--truncate` (optional): ⚠️ **WARNING** - Deletes all existing amendments before loading
- `--tunnel` (optional): Use SSH tunnel (omit for local connections)

**Expected Output:**
```
Connecting to database...
Database connection established
Preloading lookup tables...
Loading leases...
Loaded 12,990 leases
Starting data load from lease_data/XX_CC_TP_AmendmentOthersDetails_V1(Sheet1).csv
Total rows in file: 139,151
Deduplicating amendments...
Deduplicated 139,151 rows to 44,861 unique amendments
Loading amendments: 100%|██████████| 44861/44861 [01:15<00:00, 595.00 rows/s]
Updating leases with latest amendment information...
Updated 8,500 leases with latest amendment info
OVERALL LOAD SUMMARY
Total rows processed:   139,151
Successful inserts:     44,861
Failed rows:            0
Skipped rows:            0
```

---

## Complete Example: All Steps in Sequence

Here's the complete sequence to load all data:

```bash
# Step 1: Load tenant profiles
python3 load_tenant_profiles.py \
  --db-url "postgresql://postgres:postgres@localhost:6003/cenomi" \
  --csv-file "lease_data/tenant_profile.csv"

# Step 2: Load leases
python3 load_leases.py \
  --db-url "postgresql://postgres:postgres@localhost:6003/cenomi" \
  --csv-file "lease_data/XX_CC_TP_AmendmentOriginalDetails_V1(Sheet1).csv"

# Step 3: Load leased units
python3 load_leased_units.py \
  --db-url "postgresql://postgres:postgres@localhost:6003/cenomi" \
  --csv-file "lease_data/XX_CC_TP_LeaseAmendmentUnit_V1(Sheet1).csv"

# Step 4: Load amendments
python3 load_amendments.py \
  --db-url "postgresql://postgres:postgres@localhost:6003/cenomi" \
  --csv-file "lease_data/XX_CC_TP_AmendmentOthersDetails_V1(Sheet1).csv"
```

---

## CSV Files Reference

All required CSV files are located in the `lease_data/` folder:

| Step | File Name | Description |
|------|-----------|-------------|
| Step 1 | `tenant_profile.csv` | Tenant profile data |
| Step 2 | `XX_CC_TP_AmendmentOriginalDetails_V1(Sheet1).csv` | Lease data |
| Step 3 | `XX_CC_TP_LeaseAmendmentUnit_V1(Sheet1).csv` | Leased units data |
| Step 4 | `XX_CC_TP_AmendmentOthersDetails_V1(Sheet1).csv` | Amendment data |

---

## Verifying the Load

After each step, you can verify the data was loaded correctly:

```sql
-- After Step 1: Check tenant profiles
SELECT COUNT(*) FROM cenomi.tenant_profiles;
SELECT COUNT(*) FROM cenomi.tenant_profiles WHERE prospective = FALSE;

-- After Step 2: Check leases
SELECT COUNT(*) FROM cenomi.leases;
SELECT contract_status, COUNT(*) FROM cenomi.leases GROUP BY contract_status;
SELECT COUNT(*) FROM cenomi.brands;

-- After Step 3: Check leased units
SELECT COUNT(*) FROM cenomi.leased_units;
SELECT COUNT(DISTINCT lease_id) FROM cenomi.leased_units;
SELECT COUNT(DISTINCT unit_id) FROM cenomi.leased_units;

-- After Step 4: Check amendments
SELECT COUNT(*) FROM cenomi.leased_units_amendments;
SELECT COUNT(*) FROM cenomi.leases WHERE latest_amendment IS NOT NULL;
```

---

## Log Files

Each script creates detailed log files in the current directory:

- `tenant_profile_loader.log` - Complete execution log for tenant profiles
- `lease_loader.log` - Complete execution log for leases
- `leased_units_loader.log` - Complete execution log for leased units
- `amendments_loader.log` - Complete execution log for amendments
- `*_errors.log` - Error logs (created only if errors occur)

**Tip:** Check the log files if you encounter any issues or want to see detailed processing information.

---

## Troubleshooting

### Issue: "relation does not exist"

**Solution:** Verify that the database schema and tables exist:
```sql
SELECT table_name 
FROM information_schema.tables 
WHERE table_schema = 'cenomi' 
AND table_name IN ('tenant_profiles', 'leases', 'leased_units', 'leased_units_amendments');
```

### Issue: "connection refused" or connection errors

**Solution:** Verify your database connection:
```bash
# Test connection
psql "postgresql://postgres:postgres@localhost:6003/cenomi" -c "SELECT 1"
```

### Issue: CSV file not found

**Solution:** 
1. Verify you're in the correct directory (should be `/Users/spurge/Cenomi/scripts`)
2. Check that the `lease_data/` folder exists and contains the CSV files
3. Use absolute paths if needed:
   ```bash
   python3 load_tenant_profiles.py \
     --db-url "postgresql://..." \
     --csv-file "/Users/spurge/Cenomi/scripts/lease_data/tenant_profile.csv"
   ```

### Issue: High number of skipped rows

**This is normal behavior:**
- **Tenant Profiles:** Rows may be skipped if `LastModifiedDate` is older than existing data
- **Leases:** Rows may be skipped if tenant profile doesn't exist or lease is not activated
- **Leased Units:** Rows may be skipped if:
  - Lease doesn't exist or is not activated
  - Unit doesn't exist in the units table
- **Amendments:** Rows may be skipped if lease doesn't exist

Check the `*_skipped_*.csv` files generated by the loaders to see which rows were skipped and why.

---

## Important Notes

1. **Execution Order:** Always run the steps in order (1 → 2 → 3 → 4). Each step depends on the previous one.

2. **UPSERT Logic:** All loaders use intelligent UPSERT:
   - New records are inserted
   - Existing records are updated only if the CSV `LastModifiedDate` is newer than the database `pms_last_modified_at`
   - This allows you to safely re-run the loaders without duplicating data

3. **Transaction Safety:** All operations run within transactions:
   - If any step fails, the transaction is rolled back
   - Data integrity is maintained

4. **Foreign Keys:** The loaders preserve foreign key relationships:
   - `lease_id` in leased units and amendments is never updated
   - `tenant_profile_id` in leases is never updated

---

## Need Help?

- Check the log files for detailed execution information
- Review `*_skipped_*.csv` files to see which rows were skipped and why
- Verify CSV file paths and column names match expected format
- Ensure database connection details are correct
