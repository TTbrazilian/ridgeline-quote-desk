"""Tunable pipeline settings."""

# A line needs review when its confidence is below this or it carries any flag.
THRESHOLD = 1.00

# Description matching
MIN_DESCRIPTION_SCORE = 60  # below this the item is treated as not carried
AMBIGUITY_GAP = 5  # top-1 minus top-2 below this -> ambiguous
AMBIGUITY_PENALTY = 0.15
SIZE_TOKEN_BONUS = 5  # per size token shared by line and product
SIZE_TOKEN_PENALTY = 5  # per line size token the product lacks
UNIT_MATCH_BONUS = 3  # requested unit equals the catalog unit (tie-breaker)
SAME_AS_ABOVE_CAP = 0.75
