# Security policy

## Supported versions

The latest `0.2.x` release receives security fixes while it is the current release line.

## Reporting a vulnerability

Please avoid public issue details for a suspected vulnerability. Contact the maintainers through the private security channel configured for the repository, including a short reproduction, affected version, impact, and suggested mitigation. Do not include access tokens, passwords, private URLs, or other credentials in a report.

GitHub is read through the local GitHub CLI, with read commands only. The homepage and README link checks send plain GET requests to other websites, without GitHub credentials, and do not contact private-network addresses. The package does not receive or store GitHub credentials.
