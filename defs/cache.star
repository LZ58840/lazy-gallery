# heph keeps 1 result for each target by default, so two branches would delete
# each other's results. Every cached target uses one of these values, and
# //:build_rules checks it.
SMALL = {"enabled": True, "history": 50}  # tests, checks, lists
BIG = {"enabled": True, "history": 10}  # installed packages, archives, pages, fixtures, seed data
