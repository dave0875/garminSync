# Experimental cloud acquisition (#59–#66)

The native USB backup remains authoritative and unchanged. This initial slice is an offline acquisition core with an injected client, not a live login implementation. It deliberately does not alter the existing native-only CI guard. A subsequent reviewed change must explicitly scope that guard before adding the optional network dependency.

Use a separate private local staging directory, never the existing native backup or Drive mount. Original archives are parsed without extracting arbitrary paths; immutable FIT revisions use activity ID and SHA-256. Header, length and FIT CRC checks are implemented; SDK semantic validation remains outstanding. Pagination is bounded and reports when the limit is reached; repeated downloads are intentional for revision detection. No durable cursor, lock, account binding, MFA bootstrap, wellness acquisition, Drive publication or scheduling yet. Synthetic tests: python3 -m unittest discover -s tests -p test_cloud_acquisition.py -v.

Live qualification requires pinned client version, local-only credentials, account binding, full FIT validation, retry/backoff and seven-day parity. Do not deploy this slice.
