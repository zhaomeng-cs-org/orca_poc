"""Smart Query backend.

Two independently runnable ASGI services share this package:

* ``app.admin``  — control plane, served under ``/api/v1/admin``
* ``app.query``  — data plane, served under ``/api/v1/query``
"""

__version__ = "0.1.0"
