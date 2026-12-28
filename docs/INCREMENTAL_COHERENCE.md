# Native affected-pass scheduling

`native/mncs/automation/coherence.mncs` owns current/affected/recovery/bootstrap
classification over bounded input subscriptions and fact observations. Its
`route_batch` function accepts up to sixteen eight-scalar rows, returning one
ordered disposition per row. Unknown observation chains require reconciliation;
missing established results require bootstrap. An unrelated selected scope stays
quiet. Declared input intersection, an existing revisit event or a matured
boundary deadline can wake established work.

`native/mncs/automation/revisit.mncs` is the shared generic wait/event law.
Projection's public `revisit_tick` delegates to it, preserving its existing
wait/event vocabulary and all established behavior. The coherence classifier
uses the same law, rather than another host retry implementation.

Environment owns subscription transport and invokes domain owners. It does not
interpret a scheduled pass as permission to repair or as a verification verdict.
`classify_files` classifies declaration spelling before prose and conservatively
classifies other files as source. It makes no assertion about semantic function
impact; Language Service remains that authority.

Native regression cases live in `tests/test_coherence.py`. For an isolated
worktree, existing integration tests accept `MNCS_WORKSPACE_ROOT`; the native
transport's existing `MNCS_TEST_NATIVE` supplies Test-owned assertion libraries.
Use `MNCS_CACHE_DIR` to override the cache location. When it is unset, the
bridge uses `MNCS_PROVIDER_CACHE` if Environment supplied one before falling
back to the user cache. These are fixture/provider addresses, not equivalence
identities.

## Environment invocation

The read-only `coherence-routing/1` declaration binds the installed
`mncs-gen10` CLI to `route_batch` in this checkout. Supply `--args-json`
with one typed sequence of rows. Each row contains eight unsigned integers
in the order current, chain known, interests, changes, scope matches, wait,
event and due. Require a returned call and one result per input in order.
The codes 0, 1, 2 and 3 mean current, affected, bounded reconciliation
and bootstrap. The invocation neither authorizes a repair nor updates a cache
of operational decisions.

The separate `automation-reconciliation/1` plan transport consumes
`--request PATH`. Its fixed `--installed-gen10` mode uses only the installed
`mncs-gen10` command and reports its SHA-256 alongside the compiled artifact
identity. An absent command fails closed even if a sibling build or `MNCS_BIN`
exists. The planner still evaluates the owner’s `plan_tick` natively.
