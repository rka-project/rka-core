"""Internal ``rka_*`` handlers, one module per domain (#182).

Each module registers its handlers in ``rka.mcp.core._TOOL_REGISTRY`` as it
is imported. The modules are imported here, in the order the handlers were
defined in the single-file ``rka/mcp/server.py``, so the registry order does
not depend on which module a caller happens to import first.
"""

from rka.mcp.handlers import knowledge  # noqa: F401
from rka.mcp.handlers import decision_ux  # noqa: F401
from rka.mcp.handlers import hooks  # noqa: F401
from rka.mcp.handlers import missions  # noqa: F401
from rka.mcp.handlers import checkpoints  # noqa: F401
from rka.mcp.handlers import retrieval  # noqa: F401
from rka.mcp.handlers import projects  # noqa: F401
from rka.mcp.handlers import academic_import  # noqa: F401
from rka.mcp.handlers import context  # noqa: F401
from rka.mcp.handlers import academic_search  # noqa: F401
from rka.mcp.handlers import workspace  # noqa: F401
from rka.mcp.handlers import graph  # noqa: F401
from rka.mcp.handlers import session  # noqa: F401
from rka.mcp.handlers import research_map  # noqa: F401
from rka.mcp.handlers import sources  # noqa: F401
from rka.mcp.handlers import experiments  # noqa: F401
from rka.mcp.handlers import manuscript_planning  # noqa: F401
from rka.mcp.handlers import semantic_patches  # noqa: F401
from rka.mcp.handlers import claims  # noqa: F401
from rka.mcp.handlers import provenance  # noqa: F401
from rka.mcp.handlers import review  # noqa: F401
from rka.mcp.handlers import researcher  # noqa: F401
from rka.mcp.handlers import freshness  # noqa: F401
from rka.mcp.handlers import maintenance  # noqa: F401
from rka.mcp.handlers import manuscript  # noqa: F401
