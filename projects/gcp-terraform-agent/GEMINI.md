# GCP Terraform Agent — Engineering Guidelines

- **Cloud Foundation Fabric Version:** Target `v60.0.0` modules under
  `GoogleCloudPlatform/cloud-foundation-fabric` (`modules/<name>?ref=v60.0.0`).
  Never reference `modules/gke-cluster` (split into `gke-cluster-standard` and
  `gke-cluster-autopilot`).
- **Session Isolation:** Never introduce process-global mutable dicts
  (`SESSION_STATE`) or shared disk paths. Always scope workspaces and state via
  `tool_context` and validated `session_id` helpers in `app/tools/workspace.py`.
- **Compiler Validation:** Changes to Terraform generation must pass
  `python-hcl2` AST parsing, `terraform fmt -check`, and `terraform validate`
  before handoff.
- **Security:** Sanitize all uploads (`save_uploaded_estimate`), reject
  non-HTTPS Git URLs (`validate_public_https_git_url`), sanitize rendered HTML
  in `app/static/index.html`, and never execute `terraform apply` automatically
  inside the portal.
