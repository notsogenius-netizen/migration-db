# JSON to CSV Converter

A simple Python script to convert an array of JSON objects to a CSV file.

## Features

- Automatically uses the first object's keys as CSV column headers
- Handles missing keys in objects (fills with None)
- Supports reading from file or stdin
- Configurable encoding (useful for BOM handling)

## Usage

### Basic Usage

```bash
# From file
python json_to_csv.py --input data.json --output data.csv

# From stdin
cat data.json | python json_to_csv.py --output data.csv

# Short form
python json_to_csv.py -i data.json -o data.csv
```

### With BOM Encoding

```bash
python json_to_csv.py --input data.json --output data.csv --encoding utf-8-sig
```

## Input Format

The script expects a JSON array of objects, where all objects have the same structure:

```json
[
  {
    "id": 1,
    "name": "John",
    "email": "john@example.com"
  },
  {
    "id": 2,
    "name": "Jane",
    "email": "jane@example.com"
  }
]
```

## Output

The CSV file will have:
- Column headers from the first object's keys
- One row per object in the array
- Missing keys filled with empty values

## Example

**Input (data.json):**
```json
[
  {"id": 1, "name": "John", "age": 30},
  {"id": 2, "name": "Jane", "age": 25},
  {"id": 3, "name": "Bob"}
]
```

**Output (data.csv):**
```csv
id,name,age
1,John,30
2,Jane,25
3,Bob,
```

## Requirements

- Python 3.6+
- No external dependencies (uses only standard library)



