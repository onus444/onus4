"""Re-export shim — the Poisson tail math moved to ``props_core.poisson``
(pure count-prop math every sport shares). Every existing import keeps working.
"""

from props_core.poisson import (poisson_at_least,  # noqa: F401
                                poisson_at_least_one, poisson_over,
                                prob_for_threshold, tail_family)
