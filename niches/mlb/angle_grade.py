"""Re-export shim — the sportsbook grade moved to ``props_core.angle_grade``
(pure and sport-agnostic). Every existing import keeps working.
"""

from props_core.angle_grade import (GRADE_PASS, GRADE_PRIME,  # noqa: F401
                                    GRADE_SOLID, grade_angle, proven_negative,
                                    proven_positive, stamp_grades)
