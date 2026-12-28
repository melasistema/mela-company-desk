"""From ``staging`` into ``core``: one row per real company, and one per real invoice.

:mod:`.normalize` says what is equal, :mod:`.resolve` and :mod:`.invoices` which records are the
same, :mod:`.load` writes the result, and :mod:`.review` is where people settle what is uncertain.
"""
