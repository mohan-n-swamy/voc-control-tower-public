# src/lib — in-process Python libraries for voc-control-tower
#
# Libraries (no FastAPI/typer surface):
#   rules_engine    — YAML rule loading + evaluation (LLD §10)
#   snowflake_client — PAT-auth Snowflake gateway (LLD §11)
#   pii_scrubber    — regex PII redaction + residual detection (LLD §12)
#   name_resolver   — exact + variant + fuzzy FieldSpecialist name → specialist_id (LLD §13)
