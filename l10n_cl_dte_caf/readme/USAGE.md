Assign **DTE Manager** to users who register and validate CAF files and
**DTE User** to users who inspect authorization metadata for their allowed
companies. CAF authorizations are under *Invoicing / Accounting >
Customers > CAF Authorizations*, which is visible to Invoicing users.

Upload the CAF file downloaded from the SII and click **Validate**. A CAF file
can be registered only once in a root company and its branches, because they
share the same RUT. Validation checks that:

- the file is a well-formed CAF without DTD or entity declarations;
- its RSA private key, public key and the DA public key are one key pair;
- the DA document type, folio range, authorization date and issuer RUT match
  the record, and the RUT is the company's;
- the CAF is not dated in the future, and CAFs of documents that grant VAT
  credit (33, 43, 46, 56 and 61) are used within six months of their
  authorization date, as required by Res. Ex. SII N° 58 of 2017. The last
  usable day is the day before the authorization date plus six months;
- no other validated CAF of the same document type and SII environment covers
  any of its folios in the same root company or its branches. Branches report
  with the RUT of their root company, so they share its folio ranges.

The SII signature on the CAF (FRMA) is not verified locally. A CAF is trusted
because it is downloaded from the SII. Do not load CAF files from other
sources.

A validated CAF cannot be changed. **Revoke** withdraws it and frees its folio
range for another CAF, but folios it already reserved are never reused.

Issuance features reserve folios through `action_reserve_folio`, which takes a
draft electronic document and a reservation key. It assigns the lowest free
folio of the CAF, records the CAF as evidence on the document and moves it to
*Folio Reserved*. Calling it again with the same key and document returns the
same folio, so a retried request never takes a second number. A folio number
is unique per document type and SII environment across the root company and
its branches, so a branch never reuses a folio of its root company. If two
transactions reserve the same folio at once, one of them fails with a
serialization error and Odoo retries it.

Reserved folios are listed under *Invoicing / Accounting > Customers >
Reserved Folios*. A folio is marked as issued once its document is signed, or
voided with a reason if it will not be used. Voided folios are not reused.
