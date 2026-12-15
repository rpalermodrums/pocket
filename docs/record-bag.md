# Shared record bags

> **In brief.** A record bag is your crate: a sealed list of records, each with
> optional notes such as energy, tempo candidates or a role like "opener", and
> each note credited to whoever made it. Titles and Spotify links describe a
> release. Only a verified local audio file identifies an actual recording.
> [Weave](weave.md) and [Whisker](whisker.md) both plan from a bag.

A record bag is a sealed, immutable catalog used by Weave and Whisker.
Titles, Spotify URIs and musical annotations remain catalog evidence. Only a
verified local `audio.identity` identifies recording bytes.

```python
from pocket_music.record_bag import create_record_bag, query_record_bag

bag = create_record_bag([
    {"track_id": "record-a", "title": "A record", "artists": ["An artist"],
     "catalog_source": "user_list",
     "profile": {"roles": ["opening"], "provenance": "user"}},
], "new-bag-directory", "Friday records")
page = query_record_bag(bag["handle"], limit=20)
```

Public functions are `create_record_bag(tracks, output_dir, title)`,
`create_aural_record_bag(tracks, output_dir, title)`,
`load_record_bag(handle)`, `query_record_bag(handle, query="", *, limit=20,
offset=0)` and `revise_record_bag(handle, tracks, output_dir, title=None)`.
The `BagHandle` contains schema `pocket.record-bag-handle/v1`, manifest path and
SHA-256. Both the handle digest and adjacent seal must match on load. Output
directories must be new. Revisions retain the parent handle and never rewrite an
earlier catalog. Input order and stable track IDs are preserved; duplicate IDs
are rejected. Search matches IDs, titles, artists and tags, with explicit paging.

Inputs use `selection_types.BagTrackInput` (or `AuralBagTrackInput` when passing `aural_path` to `create_aural_record_bag`). Optional unknown fields may be absent
or null. A nonempty profile must explicitly attribute values to `user`,
`agent_hypothesis` or `measured`. Energy, vocal density, `sub_bass_weight` and `syncopation` use 0–1, and BPM uses
20–400, with at most eight BPM candidates. `create_aural_record_bag` verifies each `.aural` store against the recording's identity, fills only missing acoustic fields (`bpm`, `bpm_candidates`, `key`, `sub_bass_weight`, `spectral_centroid`, `syncopation`, `intro_chroma`, `outro_chroma`, `integrated_lufs`, `crest_factor_db`, `tonal_confidence`, `modulation_detected`) with `provenance: "measured"`, preserves caller-supplied annotations and records `measured_musical_properties_added` in the summary. These are supplied values or measured signal properties, never a human listening
verdict. Spotify-derived catalog
metadata remains identified by `catalog_source`; model input provenance is a
separate contract. Unavailable entries can remain in the bag with `available:
false`, allowing later tools to exclude them without deleting their identity.

If `local_path` is supplied, creation verifies complete byte identity and the
decoded header. The caller's path and profile remain unchanged. A derived `audio`
field holds `status: identified`, the AssetRef in `identity`, an absolute lexical
`reference_path`, and `file_version` (device, inode, size, mtime and ctime).
`expected_audio_sha256`, when supplied, must match. Source regions require local
identified audio and exact in-bounds integer frames. No audio is copied or altered.

Loading checks current local version stamps and reference retargeting. A missing,
replaced or modified local recording invalidates use of that bag until an explicit
new revision is created; it is not silently replaced by a similarly titled file.
A catalog-only bag remains usable offline without media. The stamp check is a
local version check, not a defense against privileged metadata manipulation.

Bag files contain local paths and potentially private library annotations. Keep
them outside public Git repositories. The public tests generate their own media
and catalogs at runtime.
