"""Connections to other systems. One for now: Nik, an incident response platform.

- ``models``: what is stored.
- ``client``: the only way out: one origin, under ``/api/``, over a trusted TLS connection.
- ``openapi``: the catalogue of operations, made from the API description of the instance.
- ``results``: what an answer of the instance is turned into, and its TLP.
- ``nik``: the source of tools (``orchestrator.tools``) and what the administrators see.
- ``playbooks``: the sessions a playbook of Nik starts.
"""
