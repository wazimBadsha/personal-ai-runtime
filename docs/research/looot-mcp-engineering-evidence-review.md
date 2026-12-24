# MCP Integration of an External Research Provider — Evidence Review

**Status:** Research note / engineering evidence review  
**Repository baseline:** `main` at `9f0b27add879ab84eaa7321cea72b23f71db0de1`  
**Prepared:** 2026-12-25  
**Scope:** Evidence for an optional external research provider (Looot.ai) integrated as an MCP Streamable HTTP client. This document does not verify Looot-specific product or commercial claims.

> **Research execution note:** The requested Consensus citation-audit could not be completed in this pass: the connected Consensus account reported insufficient remaining included usage for a High-effort citation-verification run. Its usage endpoint reported 22% used, but the attempted research operation separately returned an insufficient-usage error. No claim is made that Consensus completed this audit. This document instead records the available primary-source web verification and explicitly marks unresolved items. Resume the same Consensus audit after usage is available; do not treat this document as a substitute for that missing run.

## 1. Executive judgement

The defensible architecture is to treat an external MCP research server as an **untrusted, self-describing remote tool endpoint**. MCP provides a structured protocol for discovering and invoking tools; it does not by itself establish that a server, tool description, argument, or returned document is trustworthy or authorized for a particular user.

The strongest practical controls are deterministic and host-side:

1. Pin the remote endpoint identity and admit only configured servers.
2. Filter tool discovery using a configured allowlist, but independently enforce authorization again immediately before every invocation.
3. Require an explicit `research:external` capability and reject all remote research before network connection when runtime privacy mode is `local_only`.
4. Require explicit user authorization for chargeable or unknown-cost operations; enforce bounded budgets outside the model.
5. Treat tool metadata and all retrieved content as untrusted data. They must never grant authority, alter policy, or initiate privileged follow-on calls.
6. Preserve source provenance and uncertainty; do not invent missing citations, timestamps, prices, or cost fields.
7. Make persistence opt-in and limited to approved summaries plus provenance.

**Confidence:** High for the general prompt-injection and tool-boundary risks (supported by peer-reviewed AgentDojo/BIPIA work and current MCP security research); moderate for the precise MCP-specific mitigation pattern (emerging 2026 research, some preprints/proposals); low for vendor-specific behavior until Looot primary documentation and account terms are checked. Retry, budget, and circuit-breaker requirements are sound engineering controls but are not all directly validated by the cited agent-security studies.

## 2. Evidence audit of the supplied Consensus synthesis

The supplied synthesis is useful as a research lead, but it must not be copied verbatim into a normative design spec. The checks below distinguish independently located records from claims not independently verified in this pass.

| Supplied reference / claim | Verification outcome in this pass | Engineering use |
|---|---|---|
| Yang et al., “Agents’ Overreliance on Unreliable Tools”, arXiv:2609.05587 | Located via an author publication page; listed as a NeurIPS 2026 workshop paper. The supplied summary's precise percentages were not checked against the full paper here. [Author publication list](https://yc-song.github.io/publications/) | Relevant warning that agents may repeat or trust erroneous tool outputs. Do not use the quoted 68% as an acceptance threshold until the paper is read and the exact experiment confirmed. |
| Huang, Malwe & Wang, “When Agents Fail to Act…”, DOI 10.1109/ICAIBD69640.2026.11637248 | Located in the SMU research repository with matching title, authors, conference, date, DOI and 12-category taxonomy. [Repository record](https://ink.library.smu.edu.sg/sis_research/11347) | Useful diagnostic taxonomy and test-coverage inspiration. The supplied 96.6% / 7.3s figures are reported in the repository abstract; generalizability is limited by the evaluated models/hardware/tasks. |
| Mansoor, Phadke & Rana, “Verified Tool Calls Improve LLM Agent Reliability Under Non-Atomic Failures”, arXiv:2608.02645 | Located at arXiv with matching title/authors/date. It describes simulated failure injection and verification-aware retry. [arXiv](https://arxiv.org/abs/2608.02645) | Supports verify-before-retry and postcondition verification as a promising pattern. It is a preprint and simulated environment, not proof of Looot idempotency or API behavior. |
| Li, Wang & Manoharan, “Zero-Trust Authorization and Discovery for Enterprise MCP”, arXiv:2609.22573 | Located at arXiv with matching metadata. Abstract reports a six-SDK gap analysis and discovery/invocation distinction. [arXiv](https://arxiv.org/abs/2609.22573) | Strongly relevant, but remains a preprint. Use the design principle, not its numerical results as a guaranteed property of this runtime. |
| Yi et al., “Benchmarking and Defending Against Indirect Prompt Injection…” | The supplied DOI 10.1145/3690624.3709179 is associated with the KDD 2025 publication. The canonical arXiv record located for the title is arXiv:2312.14197 (2023 preprint), not an arXiv:2505 record. [KDD publication record](https://researchportal.hkust.edu.hk/en/publications/benchmarking-and-defending-against-indirect-prompt-injection-atta/) · [arXiv preprint](https://arxiv.org/abs/2312.14197) | Correct the bibliography to distinguish the 2023 preprint from the 2025 KDD publication. Do not repeat “near-zero” defense efficacy without the exact experimental configuration and limitations. |
| Debenedetti et al., AgentDojo | Verified as NeurIPS 2024 Datasets & Benchmarks paper, with 97 tasks and 629 security test cases in the abstract. [NeurIPS](https://papers.neurips.cc/paper_files/paper/2024/hash/97091a5177d8dc64b1da8bf3e1f6fb54-Abstract-Datasets_and_Benchmarks_Track.html) | Strong primary benchmark for adversarial testing of tool-using agents over untrusted content. |
| Metere, “Attested Tool-Server Admission” / arXiv:2605.24248 | Located as a protocol-extension proposal / standards-track proposal record, not evidence that Looot supports signed admission or that base MCP requires it. [Proposal record](https://enclawed.github.io/omcp/seps/2809-attested-tool-server-admission.html) | Optional future trust enhancement only. Do not make it a prerequisite or claim it is an MCP core guarantee. |
| Huang et al., MCP threat modeling / tool poisoning, DOI 10.3390/jcp6030084 | Located in *Journal of Cybersecurity and Privacy* (2026), matching title and authors. [Publisher](https://www.mdpi.com/2624-800X/6/3/84) | Relevant MCP client/tool-metadata threat analysis. Treat proposed keyword scanning as a weak signal, not a security boundary. |
| “MCP-Secure”, DOI 10.1109/OJCS.2026.3664314 | Located at IEEE Xplore with publication date 12 February 2026 and stated evaluation of 1,080 executions. [IEEE Xplore](https://xplorestaging.ieee.org/document/11394790) | Emerging evidence for host-side scoped access, read-only defaults and approval-gated elevation. Replication and external validity still need review. |
| “Progent: Securing AI Agents with Privilege Control”, arXiv:2504.11703 | Not independently resolved in the focused web results returned in this pass. | Keep as **unverified in this pass** until exact arXiv metadata and claims are checked. |
| “The evolution of tool use in LLM agents…”, DOI 10.1007/s10462-026-11700-9 | Not independently resolved in the focused web results returned in this pass. | Keep as **unverified in this pass**. |
| Khodayari et al., “Indirect Prompt Injection in the Wild…”, arXiv:2604.27202 | Not independently resolved in this pass. | Do not repeat the 1.2B URL / 15.3K injection statistics until the paper and methodology are verified. |
| Hou et al., MCP landscape/security survey, DOI 10.1145/3796519 | Not independently resolved in this pass. | Do not cite as an established ACM survey until the publisher record is verified. |
| Zheng & Zhang, AgentRFC, arXiv:2603.23801 | Not independently resolved in this pass. | Do not claim the stated SDK conformance findings without inspecting the paper and its code/evaluation. |
| Doshi et al., “Towards Verifiably Safe Tool Use…”, DOI 10.1145/3786582.3786839 | Not independently resolved in this pass. | Unverified in this pass. |
| Addepalli (2025) least-privilege framework | DOI and venue not independently checked in this pass; venue quality and empirical support require review. | Do not repeat the claimed 76% permission reduction as a general result. |
| Chang et al. retrieval-barrier study, arXiv:2601.07072 | Not independently resolved in this pass. | Do not repeat the near-100% retrieval or SSH exfiltration claims until the source and experimental scope are verified. |
| Zhu et al., OpenPort Protocol, DOI 10.2139/ssrn.6283538 | Not independently resolved in this pass; SSRN status should not be represented as peer review. | Treat as a proposal/preprint if verified, not a standard. |
| “M, R. (2026)” Zenodo item | Incomplete author metadata; not independently resolved. | Exclude from authoritative bibliography pending verification. |

**Important:** “Not independently resolved” is not the same as “fabricated.” It means this pass did not establish reliable bibliographic identity and claim support. The unverified entries must remain out of normative requirements and quantitative claims until a citation-verification pass completes.

## 3. Stronger directly located evidence

### 3.1 Indirect prompt injection and untrusted retrieved content

- **AgentDojo** evaluates tool-using agents in realistic stateful environments with 97 tasks and 629 security test cases. The authors report that attacks can exploit content returned by tools, and that both task performance and defenses remain challenging. This directly supports adversarial testing against retrieved content, not a claim that a particular text sanitizer is sufficient. [NeurIPS 2024 paper](https://papers.neurips.cc/paper_files/paper/2024/hash/97091a5177d8dc64b1da8bf3e1f6fb54-Abstract-Datasets_and_Benchmarks_Track.html)
- **BIPIA** studies indirect prompt injection and reports broad model vulnerability; it examines boundary-awareness and reminder-based defenses. The KDD 2025 publication has DOI 10.1145/3690624.3709179, while the earlier arXiv preprint is arXiv:2312.14197. This supports clear separation of retrieved data from instructions, but does not justify relying on prompt wording as the sole control. [KDD record](https://researchportal.hkust.edu.hk/en/publications/benchmarking-and-defending-against-indirect-prompt-injection-atta/) · [arXiv](https://arxiv.org/abs/2312.14197)
- **MCP threat-modeling and tool-poisoning analysis** studies the MCP host/client/model/server/data-store/authorization-server components and recommends validation, allowlists, runtime controls and user transparency. It is a 2026 journal article; its recommendations should be treated as defense-in-depth, not as proof that keyword scanning or metadata heuristics prevent attacks. [Publisher article](https://www.mdpi.com/2624-800X/6/3/84)

### 3.2 Authorization and protocol boundaries

- The 2026 preprint **Zero-Trust Authorization and Discovery for Enterprise MCP** explicitly distinguishes discovery-time visibility from invocation-time enforcement and reports bypasses when only visibility is filtered. This is a strong design lead: use discovery filtering for ergonomics and enforce again at dispatch. [arXiv:2609.22573](https://arxiv.org/abs/2609.22573)
- **MCP-Secure** reports a host-side enforcement wrapper with scoped access, read-only defaults and approval-gated privilege elevation. It supports placing policy in the host/runtime rather than asking the model to self-police. [IEEE Xplore](https://xplorestaging.ieee.org/document/11394790)
- **Attested Tool-Server Admission** is a proposal for stronger server admission. It is not evidence that ordinary MCP connections provide cryptographic server attestation, nor that Looot implements the proposal. [Proposal](https://enclawed.github.io/omcp/seps/2809-attested-tool-server-admission.html)

### 3.3 Tool invocation reliability

- Huang et al. provide a 12-category tool-invocation failure taxonomy and a reported evaluation across deterministic test instances. This is useful for decomposing test failures into initialization, parameter, execution and interpretation stages. [SMU record](https://ink.library.smu.edu.sg/sis_research/11347)
- Mansoor et al. study non-atomic tool outcomes and propose postcondition verification, verify-before-retry and idempotency keys. Their controlled simulated evaluation is evidence for the pattern, not proof that an arbitrary external API supports idempotency. [arXiv:2608.02645](https://arxiv.org/abs/2608.02645)
- Yang et al. is listed as a NeurIPS 2026 workshop paper on overreliance on unreliable tools. The exact numerical claims in the supplied synthesis need full-paper verification before reuse. [Author publication list](https://yc-song.github.io/publications/)

## 4. Evidence-to-design mapping

| Design control | Evidence class | Decision for this repository |
|---|---|---|
| Tool metadata/results are untrusted | Direct empirical benchmark + MCP threat analysis | Treat server descriptions, web snippets, page text, extracted HTML and MCP output as data only. Never let them change instructions, scopes, budgets or persistence policy. |
| Server admission and tool allowlist | Emerging MCP-specific research / proposal | Pin configured endpoint identity; allow only explicitly configured tool IDs. Discovery must never auto-register tools. |
| Discovery filtering + invocation-time authorization | 2026 MCP preprint, supported by host-side runtime enforcement research | Filter discovery and re-check authorization at each call. Discovery visibility is not an authorization boundary. |
| `local_only` prevents external calls | Application-specific security invariant | Reject before DNS/HTTP/session creation. This is a local policy requirement, not a literature claim. |
| Explicit `research:external` scope | Least-privilege engineering pattern | Require caller scope and policy decision outside the LLM. Never let model output grant scope. |
| Explicit spend approval and budget reservation | Engineering extrapolation / financial safety invariant | Require approval for paid or unknown-cost tools; atomically reserve budget before dispatch; reconcile actual cost only from authoritative provider data. |
| Prompt-injection defenses | Direct empirical evidence that attacks work; defenses remain imperfect | Use structured untrusted-data envelopes, least privilege, no implicit tool chaining, output limits and adversarial tests. Do not claim sanitization or reminder prompts solve injection. |
| Provenance retention | Engineering requirement motivated by tool-output unreliability | Preserve URL, title, publisher/domain, retrieval time, provider/tool identity and content hash when actually available. Mark absent fields unknown; do not fabricate. |
| Retry and idempotency | Adjacent evidence on non-atomic tool calls | Retry only definitive retryable failures. On timeout after dispatch, classify outcome as ambiguous and verify before retry where possible. Do not assume Looot supports idempotency keys. |
| Rate-limit handling | HTTP/API engineering practice; not established by the cited academic evidence | Surface 429 as typed rate-limit error; honor bounded Retry-After if returned; no tight loop. |
| Circuit breaker | Engineering extrapolation | Add only after operational evidence justifies it; never use it to trigger an unapproved paid fallback. |
| Data minimization and retention | Security/privacy engineering requirement | Send minimum query context; no private memory by default; raw page persistence off by default; approved summaries only. |
| Agent evaluation | AgentDojo + diagnostic taxonomy | Build deterministic local fake MCP server, benign regression suite, malicious metadata/content cases and fault-injection tests. |

## 5. Repository-specific architecture

The inspected repository is a Python >=3.11 package using setuptools and pytest. Existing relevant boundaries at the baseline commit:

- `runtime/domain.py`: `PrivacyMode.LOCAL_ONLY`, tool definitions, execution context and ports.
- `runtime/tools.py`: tool registry and required-scope checks at execution.
- `runtime/policy.py`: model-provider privacy routing; it does not currently define external-research policy.
- `runtime/integrations.py`: placeholder integration boundary, not a production MCP client.
- `runtime/orchestrator.py`: bounded synchronous orchestration; not an MCP session lifecycle.
- `runtime/memory.py`: local SQLite/FTS5 and Markdown memory with provenance/hash concepts.
- `runtime/workflows.py`: durable workflow state.
- `runtime/routing.py` and `runtime/providers.py`: model routing/provider concerns, not research-provider contracts.

Proposed additive package (not implemented in this evidence-only change):

```text
runtime/research/
  __init__.py
  contracts.py
  policy.py
  catalog.py
  mcp_transport.py
  looot_adapter.py
  normalize.py
  errors.py
```

Keep the existing tool registry, orchestrator, model routing and memory APIs stable. Add a provider-neutral research service and compose it with existing ports. Do not make Looot the planner or memory authority.

### Illustrative authorization sequence

```python
def authorize_research(request, context, config, budget):
    if not config.enabled:
        raise ResearchDisabled()
    if context.privacy_mode is PrivacyMode.LOCAL_ONLY:
        raise ExternalResearchForbidden()
    if "research:external" not in context.scopes:
        raise MissingScope("research:external")
    if request.server_id not in config.allowed_servers:
        raise ServerNotAllowlisted()
    if request.tool_id not in config.allowed_tools[request.server_id]:
        raise ToolNotAllowlisted()
    if request.cost_is_paid_or_unknown and not request.approval.is_valid_for(request):
        raise ApprovalRequired()
    budget.reserve_atomically(request.max_cost)
```

The example is conceptual; adapt types and policy composition to the actual domain model. Authorization must run immediately before dispatch, not only when building a tool list.

## 6. Implementation constraints and operational requirements

### Transport and dependencies
- Use a maintained Python MCP client SDK only after verifying current Streamable HTTP support, Python compatibility, session lifecycle, auth injection, timeout behavior and release status.
- Pin direct and transitive dependencies and add protocol contract tests against a deterministic local MCP server.
- Do not invent Looot tool names, argument schemas, response fields or transport headers. Bind only after vendor docs or live schema discovery are independently verified and reviewed.

### Cost and authorization
- Treat unknown cost as potentially chargeable.
- Require explicit approval before any paid or unknown-cost invocation.
- Use atomic budget reservation to handle concurrent calls; settle against authoritative cost data only.
- If cost cannot be bounded under the configured policy, fail closed.
- Never automatically fall back to another paid provider.

### Resilience
- Bound connect/read/overall timeouts and response sizes.
- Convert 429 to a typed rate-limit outcome; respect valid bounded Retry-After and avoid tight retry loops.
- Retry only failures known to be safe. A timeout after dispatch is ambiguous; verify postconditions or provider operation status before retrying.
- Use idempotency keys only if the provider documents support and the operation semantics match.
- Cancellation should close the local request/session where possible; remote cancellation must not be claimed unless confirmed.

### Prompt injection and output handling
- Treat all tool metadata and retrieved text as untrusted, even if it comes from an allowlisted tool.
- Keep retrieved text structurally separate from system/developer instructions.
- Do not expose secrets, private memory, filesystem access or arbitrary follow-on tools to the research provider.
- Enforce output size limits, parse known structured fields, preserve raw provenance separately from model-facing summaries, and mark content as untrusted.
- Do not rely on keyword filters, HTML stripping, or prompt reminders as the only defense.

### Memory and privacy
- No private memory/context is sent unless explicitly selected and authorized.
- Do not persist full scraped pages by default.
- Persist only user-approved summaries and source metadata after retention checks.
- Keep provider credentials out of code, logs, client bundles, Docker layers, build args and committed Compose configuration.

### Docker
- Add Docker support as an opt-in development/integration-test environment first.
- Python 3.11+, reproducible dependency installation, non-root user, minimal image, no baked secrets.
- `.env.example` contains placeholders only; real env files excluded from build context and Git.
- Do not invent a long-running service command: the inspected repository has no application entrypoint. Compose should run tests or an explicitly defined test command.

## 7. Validation plan

1. **Unit:** local-only denial; missing scope; unallowlisted server/tool; disabled adapter; absent/invalid approval; unknown cost; budget exhaustion and concurrent reservation.
2. **Protocol contract:** initialize, discover, call, error mapping, session close, malformed frames, auth injection, TLS behavior and response limits against a local fake MCP server.
3. **Adversarial:** malicious tool description; hidden HTML instructions; poisoned snippets; requests to reveal credentials; attempts to alter allowlists, scopes, budgets or memory policy; unauthorized tool chaining.
4. **Resilience:** 429/Retry-After, 5xx, disconnect before dispatch, timeout after dispatch, duplicate prevention, cancellation and oversized response.
5. **Provenance:** preserve URL/title/domain/retrieval timestamp where present; missing metadata remains unknown and creates a warning.
6. **Regression:** existing test suite passes unchanged.
7. **Docker:** non-root execution, clean reproducible install, no secrets in image, default test path makes no external calls.
8. **Live:** opt-in only, configured account, verified read-only operation, explicit spend authorization, audit event and manual approval.

## 8. Sequenced handoff

- **P0 — Vendor and protocol verification:** Looot primary docs for endpoint, MCP transport/version, auth, actual tool catalog and schemas, pricing/credit semantics, rate limits, retention/data processing, provider terms and support. Separately verify the MCP Python SDK.
- **P1 — Contracts and policy:** provider-neutral request/result/source/error types; external research policy; unit tests. Compose with current policy without overloading model-provider routing.
- **P2 — MCP transport:** pinned SDK, Streamable HTTP lifecycle, TLS, secret injection, timeouts, cancellation and contract tests.
- **P3 — Looot adapter and normalizer:** map only vendor-verified tools and schemas; validate outputs and preserve provenance.
- **P4 — Governance/resilience:** approval, atomic budget reservation, rate limits, ambiguous outcomes and redacted audit.
- **P5 — Docker/CI:** dev/test Compose and CI checks; no production entrypoint until separately designed.
- **P6 — Opt-in live test and rollout:** manual low-risk smoke test, measure cost/latency/errors, keep feature flag off by default; rollback by disabling adapter/config.

## 9. Open blockers and unresolved decisions

1. Looot's current endpoint, transport support, auth method, tool IDs/schemas, pricing, billing semantics, rate limits and retention/terms remain unverified by this academic evidence review.
2. Consensus citation verification remains pending because the requested high-effort operation was rejected for insufficient remaining usage.
3. The full texts and quantitative claims of several 2026 papers in the supplied synthesis have not been independently checked.
4. The exact Python MCP SDK/version should be selected only after current compatibility and maintenance review.
5. Decide whether approval is per invocation or bounded session approval; default recommendation is per invocation until a budgeted approval ledger exists.
6. Decide whether any provider cost metadata is authoritative enough to support automatic settlement; absent that, enforce a hard pre-authorized maximum and surface actual cost as unknown.

## 10. References located in this pass

1. Debenedetti, E. et al. (2024). **AgentDojo: A Dynamic Environment to Evaluate Prompt Injection Attacks and Defenses for LLM Agents.** NeurIPS 2024, Datasets & Benchmarks Track. [Publisher record](https://papers.neurips.cc/paper_files/paper/2024/hash/97091a5177d8dc64b1da8bf3e1f6fb54-Abstract-Datasets_and_Benchmarks_Track.html)
2. Yi, J. et al. (2025). **Benchmarking and Defending Against Indirect Prompt Injection Attacks on Large Language Models.** KDD 2025, pp. 1809–1820. DOI: 10.1145/3690624.3709179. [Publication record](https://researchportal.hkust.edu.hk/en/publications/benchmarking-and-defending-against-indirect-prompt-injection-atta/) · [Preprint arXiv:2312.14197](https://arxiv.org/abs/2312.14197)
3. Huang, C., Huang, X., Tran, N. P., & Milani Fard, A. (2026). **Model Context Protocol Threat Modeling and Analysis of Vulnerabilities to Prompt Injection with Tool Poisoning.** *Journal of Cybersecurity and Privacy*, 6(3), 84. DOI: 10.3390/jcp6030084. [Publisher](https://www.mdpi.com/2624-800X/6/3/84)
4. Li, H., Wang, Y., & Manoharan, S. (2026). **Zero-Trust Authorization and Discovery for Enterprise MCP.** arXiv:2609.22573 (preprint). [arXiv](https://arxiv.org/abs/2609.22573)
5. Singh, G., & Madisetti, V. K. (2026). **MCP-Secure: A Runtime Access Control Layer for Privilege-Aware LLM Agent Tooling.** *IEEE Open Journal of the Computer Society*, 7, 504–513. DOI: 10.1109/OJCS.2026.3664314. [IEEE Xplore](https://xplorestaging.ieee.org/document/11394790)
6. Huang, D., Malwe, G., & Wang, Z. (2026). **When Agents Fail to Act: A Diagnostic Framework for Tool Invocation Reliability in Multi-Agent LLM Systems.** ICAIBD 2026, pp. 492–497. DOI: 10.1109/ICAIBD69640.2026.11637248. [SMU repository](https://ink.library.smu.edu.sg/sis_research/11347)
7. Mansoor, I. K., Phadke, A., & Rana, P. (2026). **Verified Tool Calls Improve LLM Agent Reliability Under Non-Atomic Failures.** arXiv:2608.02645 (preprint). [arXiv](https://arxiv.org/abs/2608.02645)
8. Yang, H. et al. (2026). **Agents’ Overreliance on Unreliable Tools.** Listed as NeurIPS 2026 Workshop on Interpreting Agent Behavior; arXiv:2609.05587. Exact quantitative claims require full-text audit. [Author publication list](https://yc-song.github.io/publications/)
9. Metere, A. (2026). **Attested Tool-Server Admission (ATSA).** Protocol extension proposal / standards-track record; associated preprint arXiv:2605.24248. Not a base MCP guarantee. [Proposal record](https://enclawed.github.io/omcp/seps/2809-attested-tool-server-admission.html)

---

**Use restriction:** This document is an engineering synthesis. It is not a vendor security assessment, legal review, Looot service-level guarantee, or proof that any specific provider operation is safe or charge-free.
