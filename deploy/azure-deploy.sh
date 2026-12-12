#!/usr/bin/env bash
# Deploy p0 Ground Segment as a single-replica Azure Container App with secrets (no tokens in git).
# Usage:
#   SPACERACE_API_TOKEN=sr-... ANTHROPIC_API_KEY=sk-ant-... ./deploy/azure-deploy.sh
set -euo pipefail

RG="${AZURE_RESOURCE_GROUP:-p0-spacerace-rg}"
LOC="${AZURE_LOCATION:-westus2}"
ENV_NAME="${AZURE_CAE_NAME:-p0-spacerace-env}"
ACR_NAME="${AZURE_ACR_NAME:-p0spaceraceacr}"
APP_NAME="${AZURE_APP_NAME:-p0-ground-segment}"
IMAGE="${ACR_NAME}.azurecr.io/p0-ground-segment:latest"

: "${SPACERACE_API_TOKEN:?Set SPACERACE_API_TOKEN in your shell before deploying}"

az group create --name "$RG" --location "$LOC" -o none
az acr create --resource-group "$RG" --name "$ACR_NAME" --sku Basic --admin-enabled true -o none
az acr build --registry "$ACR_NAME" --image p0-ground-segment:latest .

az containerapp env create --name "$ENV_NAME" --resource-group "$RG" --location "$LOC" -o none

SECRETS="spacerace-token=${SPACERACE_API_TOKEN}"
ENV_VARS="SPACERACE_API_TOKEN=secretref:spacerace-token P0_DB_PATH=/data/p0_ground.sqlite3 P0_STOP_BUILD_AFTER_TICK=6200"
if [ -n "${ANTHROPIC_API_KEY:-}" ]; then
  SECRETS="${SECRETS} anthropic-key=${ANTHROPIC_API_KEY}"
  ENV_VARS="${ENV_VARS} ANTHROPIC_API_KEY=secretref:anthropic-key"
fi

az containerapp create \
  --name "$APP_NAME" \
  --resource-group "$RG" \
  --environment "$ENV_NAME" \
  --image "$IMAGE" \
  --registry-server "${ACR_NAME}.azurecr.io" \
  --target-port 8080 \
  --ingress external \
  --min-replicas 1 \
  --max-replicas 1 \
  --cpu 1.0 \
  --memory 2.0Gi \
  --secrets $SECRETS \
  --env-vars $ENV_VARS

echo "Deployed. Live Mission Control dashboard: https://$(az containerapp show -n "$APP_NAME" -g "$RG" --query properties.configuration.ingress.fqdn -o tsv)/dashboard"
