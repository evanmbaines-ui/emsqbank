# Learner beta

The existing service answers the original website at /web/ and the learner pilot at /beta/. The two clients have separate API prefixes, session storage keys and data directories. Admin authorization and invitation codes come from the original service. Beta accounts are separate and a password reset initiated in the beta returns to the beta. The beta requests no search indexing. An unlisted URL is not an access control.

## Data

The pilot uses the learner-beta subdirectory of the configured application data directory. Provision it with an independent copy of the question bank, a new server secret and beta evaluation mode. Do not copy accounts, sessions or learner activity. Imports using the beta admin screen update only the beta. Subsequent deploys should reuse that directory unchanged. Never automatically reseed a running pilot from the main bank. Protect the complete data directory, including both stores, in future backups.

The original bank and the pilot can diverge. Before promoting a beta, compare question IDs and revisions, review the two sets of activity separately and retain all history. Admin review, feedback exports and the minimum two nominations at 50% rule apply to the pilot.

## Checks

Run `python -B -m unittest discover -s tests -v` in the checkout. The tests use temporary data and an in-memory HTTP transport. Validate /api/health and /beta/api/health, then open both pages. For an application rollback, deploy the previous known good code and keep both data directories intact.
