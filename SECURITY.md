# Security Policy

## Reporting a vulnerability

Email **chris.bouras@henos.io**. Please don't open a public issue for a
security problem — a private report gives us a chance to ship a fix before
the details are public.

If you prefer to stay on GitHub, use
[private vulnerability reporting](https://github.com/henos-io/henosis/security/advisories/new)
on this repository instead.

Useful things to include, as far as you have them:

- what an attacker gains — read access to data, code execution, credential
  disclosure, denial of service;
- the version or commit you tested, and how henosis was configured (which
  connectors, HTTP or `--stdio`, exposed beyond localhost or not);
- steps to reproduce, ideally against a scaffolded example project
  (`henosis init halcyon-basin`) rather than your own deployment.

henosis is maintained by one person. Expect an acknowledgement within a few
days rather than a few hours. If you haven't heard back within a week, send a
follow-up — it means the first message went astray, not that it was ignored.

## Supported versions

henosis is pre-release (0.x). Only the current `main` branch is supported;
fixes land there and are not backported. Once there are tagged releases this
section will name the supported ones.

## Current security posture

Read this before reporting — some of it is known and documented, not a finding.

**The engine ships no authentication or authorization.** There are no API
keys, no user accounts, and no per-entity access control. Every REST endpoint
and MCP tool is available to anything that can reach the server. This is why
`henosis serve` and `henosis explorer` bind to `127.0.0.1` by default.

Anything reachable beyond localhost must have authentication and TLS placed in
front of it — a reverse proxy, an identity-aware gateway, or equivalent. The
absence of built-in auth is a known state of the project at this stage, so
please don't report it as a vulnerability; the design of an auth model is
tracked as ordinary project work.

Two consequences worth keeping in mind when you deploy:

- **Connector credentials are real credentials.** A project's YAML and
  environment carry the connection details for your historian, databases, and
  document stores. henosis holds schema and routing only — it never copies your
  data — but a compromised henosis process can reach every source system it is
  configured for, with whatever permissions those credentials carry. Grant them
  the narrowest read scope that works.
- **Actions write back to source systems.** Where actions are configured,
  henosis can dispatch changes into the systems of record. Treat an exposed
  server as able to do anything those actions allow.

## Scope

In scope — vulnerabilities in this repository's code:

- injection through the compiler, query builders, or connector pushdown that
  reaches a source system in a way the model shouldn't allow;
- traversal or filter paths that return data the ontology does not expose;
- credential leakage into logs, error responses, exports, or the compiled
  store;
- code execution via a crafted project YAML, ontology, or document;
- flaws in action dispatch that let an unintended action or payload through.

Not in scope:

- the absence of built-in authentication and authorization (see above);
- a deployment exposed to a network without a proxy providing auth and TLS;
- the synthetic and public data in the worked examples — it is published on
  purpose and contains nothing confidential;
- findings from automated scanners with no demonstrated impact;
- vulnerabilities in dependencies with no henosis-specific exploit path —
  report those upstream, though do tell us if henosis's usage makes one
  exploitable.

## Disclosure

We'll work with you on a coordinated disclosure: a fix on `main`, a GitHub
security advisory describing the issue and affected versions, and credit to
you by whatever name you'd like — or none, if you'd rather not be named.

Please give us a reasonable window to ship a fix before publishing. If a fix
is taking too long, tell us and we'll agree a date rather than leave you
waiting indefinitely.
