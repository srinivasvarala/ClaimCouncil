# Controls against the NAIC Model Bulletin on insurers' use of AI (December 2023)

A reading aid that maps what this POC does to the bulletin's AIS Program guidelines. **It is not a
compliance claim**: the bulletin asks a licensed insurer for a written program with board-level
accountability, which a portfolio project cannot have. States adopt their own versions; read the one
that applies. Section numbers are those of the
[adopted bulletin](https://content.naic.org/sites/default/files/2023-12-4%252520Model%252520Bulletin_Adopted_0.pdf).

| Guideline | Subject | Here | Gap |
|---|---|---|---|
| 1.3, 2.3 | Senior accountability, committees, lines of defense | Maker-checker on approvals | No organization: not met |
| 1.6, 3.1 | Constraints and controls on automation | Code decides; Cedar; autonomy levels and kill switch (ADR 0010) | No promotion criteria or sign-off for raising autonomy |
| 1.7, 2.1 | Controls across the AI life cycle | Tests and eval gate in CI; ADRs | No retirement or change-approval process |
| 1.9 | Notice to consumers that AI is used | | **Not met**: the letter does not say so and offers no appeal |
| 2.2 | Documenting compliance | Decision records (ADR 0009), audit rows | No periodic review of them |
| 2.4, 3.3 | Model inventory, documentation, reproducibility, traceability, drift | System card; model ids and file hashes per decision; replay | No drift monitoring; replay reuses fraud and valuation outputs |
| 3.2 | Data lineage, quality, bias analysis | Seeded generator; counterfactual name and state check | No bias analysis on real outcomes (there are none) |
| 3.4 | Validation and retesting | Golden set, red team, bake-off harness | No independent holdout or expert review |
| 3.5 | Protecting consumer information | Ownership checks, PII masking, no claim text in traces | No erasure process |
| 3.6 | Record retention | Records and audit tables | **Not met**: no retention schedule; teardown deletes everything |
| 4.0 | Third-party AI and data | Models used through Bedrock; ids pinned | No documented vendor due diligence |
