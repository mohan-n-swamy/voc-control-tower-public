# 2026 Open-Source Voice-of-Customer (VoC) & Fulfillment Control Tower Research

Most open-source feedback analytics pipelines stop at generic sentiment classification (`positive` / `neutral` / `negative`) or unsupervised topic clustering (`BERTopic`), which leaves operations leaders unable to assign clear owners or trigger deterministic SLAs.

`voc-control-tower-public` implements three production patterns rarely available together in open source:
1. **Dual-Axis YAML Failure Taxonomy (`rules/voc_taxonomy.yaml`):** Every NPS comment, call transcript, and chat log is classified against both the *customer symptom* and the *internal operational stage*, with explicit `fatal: true/false` flags.
2. **Golden Flow Critical-Path Accounting (`golden_flow/`):** Measures the percentage of *entered* orders that finish end-to-end with zero reschedules, zero SLA breaches, zero rework, and zero support escalations.
3. **Staff-360 & CAPA Loop Closure:** Connects individual defect patterns to coaching registries and systemic 5-Whys CAPAs (`capa-wizard-public`).
