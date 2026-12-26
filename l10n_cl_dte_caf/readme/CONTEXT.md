Folio authorizations (CAF) are the SII evidence that later features use to
reserve folios and issue DTE. This addon registers a CAF file once per RUT,
that is once in a root company and its branches,
records its SHA-256 digest so later changes can be detected, and validates it
before its folio range becomes active. It then reserves folios of that range
for electronic documents, so that no folio number is ever issued twice.
