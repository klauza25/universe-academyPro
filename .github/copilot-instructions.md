# ECC default workflow

ECC is the default engineering workflow for this repository. Apply the ECC
instructions and skills under [`instructions/ecc/`](instructions/ecc/) and
[`skills/`](skills/) unless the user explicitly says otherwise.

- For implementation tasks, follow the ECC plan -> test -> implement -> review
  -> verify workflow.
- For complex features or refactors, plan before editing.
- For bug fixes and new features, use a test-first approach when practical.
- Review code after modifications, prioritizing security and correctness.
- Load the most relevant ECC instruction files for the files being changed.
- Load the relevant ECC skill or agent from `.github/skills/` or
  `.github/agents/` when that specialization applies.
- Do not add ECC planning documents or other process files unless needed for
  the task or requested.
- Keep changes surgical, validate the smallest relevant test suite, and
  preserve existing behavior.

ECC is an additional operating convention, not a reason to bypass repository
conventions or user requirements.
