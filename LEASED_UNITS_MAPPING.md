# Leased Units Field Mapping

This document shows how JSON/CSV fields map to the `cenomi.leased_units` database table.

## JSON/CSV Field → Database Column Mapping

| JSON/CSV Field | Database Column | Type | Transformation | Notes |
|----------------|-----------------|------|----------------|-------|
| `Lease_Code` or `Tenant_Code` | `lease_id` | uuid | Lookup from `cenomi.leases` table using `pms_tenant_code` | Must exist and have `contract_status = 'Activated'` |
| `UnitID` | `unit_id` | uuid | Lookup from `cenomi.units` table using `pms_unit_id` | Must exist in units table |
| `LeaseStartDate` | `start_date` | timestamp | Parse date string | Multiple date formats supported |
| `LeaseEndDate` or `LeaseEnddate` | `end_date` | timestamp | Parse date string | Handles both `LeaseEndDate` and `LeaseEnddate` |
| `UnitMoveIn` or `leasemovein` or `unitmovein` | `move_in_date` | timestamp | Parse date string | Handles multiple field name variations |
| `CreatedDate` | `created_at` | timestamp | Parse date string | Falls back to current timestamp if missing |
| `LastModifiedDate` | `updated_on` | timestamp | Parse date string | Used for UPSERT comparison, falls back to current timestamp if missing |
| `AmendStatus` | `amend_status` | text | Direct copy (stripped) | Optional field |
| `AmendType` | `amend_type` | text | Direct copy (stripped) | Optional field |

## Generated Fields

| Field | Source | Notes |
|-------|--------|-------|
| `unit_code` | Looked up from `cenomi.units` table | Retrieved from unit lookup |
| `unit_type` | Looked up from `cenomi.units` table | Retrieved from unit lookup |
| `updated_on` | `LastModifiedDate` from CSV | Parsed from CSV, falls back to `datetime.now()` if missing |
| `created_at` | `CreatedDate` from CSV | Parsed from CSV, falls back to `datetime.now()` if missing |

## Lookup Process

### 1. Lease Lookup
- Uses `Lease_Code` (or `Tenant_Code` as fallback) to find matching lease
- Looks up in preloaded cache: `lease_cache[pms_tenant_code]`
- **Filter**: Only processes leases with `contract_status = 'Activated'`
- **Result**: Gets `lease_id` (uuid) for database insert

### 2. Unit Lookup
- Uses `UnitID` (PMS unit ID) to find matching unit
- Looks up in preloaded cache: `unit_cache[pms_unit_id]`
- **Result**: Gets `unit_id` (uuid), `unit_type`, and `pms_unit_code` for database insert

## Date Parsing

The loader supports multiple date formats:
- `%Y-%m-%dT%H:%M:%S.%f` (e.g., `2023-07-10T00:00:00.000`)
- `%Y-%m-%dT%H:%M:%S` (e.g., `2023-07-10T00:00:00`)
- `%Y-%m-%d %H:%M:%S.%f` (e.g., `2023-07-10 00:00:00.000`)
- `%Y-%m-%d %H:%M:%S` (e.g., `2023-07-10 00:00:00`)
- `%Y-%m-%d` (e.g., `2023-07-10`)
- And several other formats (see `parse_date` method)

## Example JSON Record

```json
{
  "PID": 41.0,
  "PropertyCode": "mm-str  ",
  "MallID": 41.0,
  "MallName": "Al Noor Mall",
  "LeaesID": 165953.0,
  "Lease_Code": "t0100628",
  "AmendmentID": 497088.0,
  "AmendstatusID": 1,
  "AmendStatus": "Activated",
  "Amendtypeid": 13,
  "AmendType": "Proposal",
  "UnitID": 5171.0,
  "Unit_Code": "GF089",
  "UnitArea": 221.000000,
  "FloorID": 241.0,
  "FloorCode": "GF",
  "LeaseStartDate": "2023-07-10T00:00:00",
  "LeaseEnddate": "2028-07-09T00:00:00",
  "AmendStartDate": "2023-07-10T00:00:00",
  "AmendEndDate": "2028-07-09T00:00:00",
  "leasemovein": "2023-07-10T00:00:00",
  "leasemoveout": null,
  "unitmovein": "2023-07-10T00:00:00",
  "unitmoveout": null,
  "CreatedDate": "2023-08-13T15:05:16.557",
  "LastModifiedDate": "2023-08-16T12:39:56.413"
}
```

### Mapping for this example:
- `Lease_Code: "t0100628"` → Lookup lease_id from `cenomi.leases` where `pms_tenant_code = 't0100628'`
- `UnitID: 5171.0` → Lookup unit_id from `cenomi.units` where `pms_unit_id = 5171`
- `LeaseStartDate: "2023-07-10T00:00:00"` → `start_date: 2023-07-10 00:00:00`
- `LeaseEnddate: "2028-07-09T00:00:00"` → `end_date: 2028-07-09 00:00:00`
- `unitmovein: "2023-07-10T00:00:00"` → `move_in_date: 2023-07-10 00:00:00`
- `AmendStatus: "Activated"` → `amend_status: "Activated"`
- `AmendType: "Proposal"` → `amend_type: "Proposal"`

## Fields NOT Used (but present in JSON)

These fields are present in the JSON but are not currently mapped to the database:
- `PID`, `PropertyCode`, `MallID`, `MallName` - Property information (already in units/properties tables)
- `LeaesID` - Lease ID in PMS (we use `Lease_Code` for lookup instead)
- `AmendmentID`, `AmendstatusID`, `Amendtypeid` - Amendment metadata (only status/type are stored)
- `Unit_Code`, `UnitArea` - Unit information (already in units table)
- `FloorID`, `FloorCode` - Floor information (already in units table)
- `AmendStartDate`, `AmendEndDate` - Amendment dates (we use lease dates instead)
- `leasemoveout`, `unitmoveout` - Move-out dates (not currently stored)
- `CreatedDate`, `LastModifiedDate` - PMS timestamps (not currently stored)

## Deduplication

The loader deduplicates records by `(Lease_Code, UnitID)` combination, keeping the record with the latest `CreatedDate` (if available).

## UPSERT Logic

The loader uses **intelligent UPSERT** that compares `LastModifiedDate` from CSV with existing `updated_on` in the database:

```
IF (lease_id, unit_id) exists in database THEN
    IF CSV.LastModifiedDate > DB.updated_on OR DB.updated_on IS NULL THEN
        UPDATE all fields (except lease_id, unit_id, created_at)
    ELSE
        SKIP (keep existing data)
    END IF
ELSE
    INSERT new record
END IF
```

### Fields Updated on UPSERT
When a newer record is found, these fields are updated:
- `unit_code`, `unit_type`
- `start_date`, `end_date`, `move_in_date`
- `updated_on` (from CSV `LastModifiedDate`)
- `amend_status`, `amend_type`

### Fields Never Changed
- `lease_id` - Part of unique constraint, cannot be changed
- `unit_id` - Part of unique constraint, cannot be changed
- `created_at` - Original creation time preserved (from CSV `CreatedDate` on first insert)

### Benefits
1. **Safe to Re-run**: Can run the same CSV multiple times without errors
2. **Incremental Updates**: Only updates records with newer `LastModifiedDate`
3. **Data Preservation**: Older data is never overwritten by newer loads

## Skip Conditions

Rows are skipped if:
1. **Missing lease**: `Lease_Code` not found in `cenomi.leases` table
2. **Non-activated lease**: Lease exists but `contract_status != 'Activated'`
3. **Missing UnitID**: `UnitID` field is empty or invalid
4. **Missing unit**: `UnitID` not found in `cenomi.units` table

Skipped rows are written to a CSV file: `{input_filename}_skipped_{timestamp}.csv`

