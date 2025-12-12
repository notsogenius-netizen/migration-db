#!/bin/bash
# Invoice Loader Runner Script
# This script loads environment variables and runs the invoice loader

set -e

# Load environment variables if .env file exists
if [ -f .env ]; then
    echo "Loading environment variables from .env file..."
    # Use set -a to automatically export all variables
    set -a
    source .env
    set +a
else
    echo "Warning: .env file not found. Please provide --db-url manually."
    echo "You can create one by copying .env.example to .env and updating the values."
fi

# Check if DATABASE_URL is set
if [ -z "$DATABASE_URL" ]; then
    echo "Error: DATABASE_URL is not set."
    echo "Please either:"
    echo "  1. Create a .env file with DATABASE_URL (see .env.example)"
    echo "  2. Set DATABASE_URL environment variable"
    echo "  3. Pass --db-url directly to the script"
    exit 1
fi

# Set defaults
BATCH_SIZE=${BATCH_SIZE:-10000}
CSV_FILES=${CSV_FILES:-"data output 2.csv,XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv"}
USE_TUNNEL=${USE_TUNNEL:-false}

echo "Starting invoice loader..."
echo "Database: ${DATABASE_URL%%@*}@***"  # Hide password in logs
echo "CSV Files: $CSV_FILES"
echo "Batch Size: $BATCH_SIZE"

# Check if SSH tunnel is enabled
if [ "$USE_TUNNEL" = "true" ]; then
    echo "SSH Tunnel: ENABLED"
    echo "SSH Host: ${SSH_HOST:-not set}"
    echo "SSH User: ${SSH_USER:-not set}"
    echo "DB Host: ${DB_HOST:-not set}"
    
    # Validate SSH tunnel environment variables
    if [ -z "$SSH_HOST" ] || [ -z "$SSH_USER" ] || [ -z "$SSH_KEY_FILE" ] || [ -z "$DB_HOST" ]; then
        echo ""
        echo "Error: SSH tunnel enabled but required environment variables are missing."
        echo "Required variables for SSH tunnel:"
        echo "  - SSH_HOST: Bastion server hostname/IP"
        echo "  - SSH_USER: SSH username"
        echo "  - SSH_KEY_FILE: Path to PEM key file"
        echo "  - DB_HOST: Database host within VPC"
        echo "Optional variables:"
        echo "  - SSH_PORT: SSH port (default: 22)"
        echo "  - DB_PORT: Database port (default: 5432)"
        echo ""
        echo "Example .env configuration:"
        echo "  SSH_HOST=bastion.example.com"
        echo "  SSH_USER=ec2-user"
        echo "  SSH_KEY_FILE=/path/to/key.pem"
        echo "  DB_HOST=db.vpc.internal"
        echo "  SSH_PORT=22"
        echo "  DB_PORT=5432"
        exit 1
    fi
fi

echo ""

# Convert comma-separated files to array
IFS=',' read -ra FILE_ARRAY <<< "$CSV_FILES"

# Build command with optional tunnel flag
CMD="python3 load_invoices.py --db-url \"$DATABASE_URL\" --csv-files ${FILE_ARRAY[@]} --batch-size $BATCH_SIZE"

if [ "$USE_TUNNEL" = "true" ]; then
    CMD="$CMD --tunnel"
fi

# Run the loader
eval $CMD

echo ""
echo "Loader completed. Check invoice_loader.log for details."

