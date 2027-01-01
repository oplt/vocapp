# Content review workflow

Generated and authored content moves through explicit review states. The
mobile app and generator never treat generated content as human-reviewed
automatically.

## States

| Status | Meaning | Reviewer required |
| --- | --- | --- |
| `draft` | Work in progress; not ready for learners. | No |
| `machine_validated` | Passed automated schema and semantic validation. | No |
| `human_reviewed` | A person checked language, answers, explanations, and licensing. | Yes |
| `published` | Approved for release to learners. | Yes |
| `demonstration` | Original sample content shipped to demonstrate the app. | No |

## Rules

- `human_reviewed` and `published` packs must set `review.reviewer` to the
  reviewer's name.
- `demonstration` sample packs must set both `demonstration: true` and
  `review.status: "demonstration"`, and vice versa: a demonstration pack cannot
  claim a human-reviewed status, and a non-demonstration pack cannot use the
  demonstration status.
- Keep `review.status` at `draft` or `machine_validated` until a human actually
  reviews the content. Update `review.reviewer` and `review.reviewed_at`
  (ISO 8601 date or date-time) when that happens.
- Drafts and real credentials stay out of Git; only reviewed/published or
  clearly marked demonstration content belongs in the bundled content tree.
- Never mark copyrighted or invented dataset material as original or reviewed;
  record source name, license, and attribution in course metadata.
