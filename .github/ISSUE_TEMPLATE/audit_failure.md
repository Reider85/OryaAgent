name: Security Audit Failure
description: Automatically created when pip-audit detects high/critical vulnerabilities
title: "[SECURITY] Vulnerability Alert"
labels: ["security", "dependencies", "automated"]
assignees: ["Reider85"]

---

## Security Alert Detected

The `pip-audit` gate blocked this release: high/critical vulnerabilities were
found in the locked dependencies.

### Vulnerability Summary
- **Total / high-critical counts**: see the `Audit (block on high/critical)` step output
- **Audit triggered by**: CI pipeline security check

### High/Critical Vulnerabilities

See the `Audit (block on high/critical)` step log in the failing workflow run
for the exact packages, CVE ids, CVSS scores and fix versions.

### Next Steps

1. **Update Dependencies**: Run `uv lock --upgrade` / `uv pip install --upgrade <package>` for each vulnerable package
2. **Review Changes**: Test the updated dependencies in your environment
3. **Commit Fix**: Create a PR with dependency updates
4. **Security Review**: For critical issues, involve security team review

### Additional Information

- **Full Audit Data**: See the attached JSON data for complete vulnerability details
- **NVD Database**: Visit [NVD CVE Database](https://nvd.nist.gov/vuln/search) for more information
- **CVSS Scoring**: [CVSS v3.1 Calculator](https://www.first.org/cvss/calculator/3.1)

### Pipeline Information

- **Workflow**: `.github/workflows/ci.yml`
- **Job**: `audit`
- **Trigger**: Automatic on every CI run

---

**Note**: This issue was automatically created by the CI security audit system. Please address high/critical vulnerabilities before merging any changes to main branch.
