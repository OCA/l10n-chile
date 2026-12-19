Assign **DTE Manager** to users who register and validate CAF files and
**DTE User** to users who inspect authorization metadata for their allowed
companies. CAF authorizations are under *Invoicing / Accounting >
Customers > CAF Authorizations*, which is visible to Invoicing users.

Upload the CAF file downloaded from the SII and click **Validate**. Validation
checks that:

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
range. Folio reservation for DTE issuance is a separate follow-up feature.
