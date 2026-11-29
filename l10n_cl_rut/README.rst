l10n_cl_rut
============

Validate and format Chilean RUT (Rol Unico Tributario) on partners.

Features
--------
* Validates RUT on ``res.partner`` when the country is Chile.
* Auto-formats RUT as ``XX.XXX.XXX-X`` (configurable).
* Clear error messages.

Configuration
-------------
Auto-formatting can be disabled by setting the system parameter
``l10n_cl_rut.auto_format`` to ``False``.

Credits
-------
Authors:
  * OCA

Maintainers:
  * AAMoralesC (https://github.com/AAMoralesC)