# Sanitized retained character responses

Derived offline from the HTTP 200 response envelopes `sources/001.json` through
`004.json` retained by the 2026-11-05 character-graph acceptance experiment for
subject 554779. `index`, original request URL and status identify each response;
these files are reduced fixtures, **not byte-identical complete HTTP bodies**.
No fetch is needed to run tests.

- 001: retain only the cast row for character 133201, and only role/identity keys.
- 002/004: retain character identity, original top-level summary and the first
  three infobox fields (Chinese name, aliases, gender). Preserve every alias
  value, empty entry, optional `k`, field order and array index, so original
  `/infobox/fields/2/values/0/v` and alias occurrence pointers remain unchanged.
- Keep `character.actors[0]` and its actual summary/object-infobox nesting as an
  exclusion canary, replacing biography and gender text with explicit
  `SANITIZED_ACTOR_*` sentinels. Retain the original actor ID, remove names,
  biographies, images and unrelated profile fields. Sentinels are synthetic
  redactions, not observed character facts.
- 003: retain all three relation rows in original order, original endpoint IDs,
  names, `nameCN`, `info`, relation `id/cn/desc/viceVersaTo`, flags, comments and
  total. Drop images and unrelated preview metadata. `/data/0`–`/data/2` remain
  the original occurrence coordinates; no inverse direction is inferred.

The actor canaries test actual exclusion from projected evidence, rather than
merely asserting that an output pointer lacks the word `actors`. No experiment
logs, credentials, generated scripts or model outputs are included.

## Reciprocal teacher/student regression (2026-11-06)

`teacher-student.json` is a reduced, portable fixture from the retained
`e01-schema-fixed-20261106/isolated/meta/character-graph-554779.sources.json`
and the first relation of `call-02-output.json`. It keeps exactly the two
character identities and two projected relation records for 133201/160256,
including complete original projected text, URLs, pointers, raw row digests,
and exact proposal citations. Record IDs are reconstructed and checked by
the proposal, not replaced with invented IDs. Other cast/profile records,
model facts and dispositions are omitted; the two dispositions are a bounded
test accounting projection (used/merged), not the full model response.
No credentials, actor biographies or request metadata are included.

The row owned by 133201 targets 160256 with type 2012/老师; the reciprocal row
owned by 160256 targets 133201 with type 2011/学生. Thus the target of the
老师 row is the teacher, not its owner. Tests require both cited rows and
exact reciprocal endpoints/types/labels; neither a pretty label nor an
unresolved inverse declaration establishes direction alone. The complete
unmodified proposal is separately replayed locally in the fix report.
