"""papaia Flow provider contract ``v1alpha`` (part 1.7, ADR 0008, ADR 0009).

* :mod:`papaia_flow_contract.spec`, :mod:`~papaia_flow_contract.limits`,
  ``signing``, ``sealing``, ``context``, ``tls``, ``pki``, ``metrics`` and
  ``tracing``: aliases of the modules of ``papaia-flow-contract-core``, the
  part a provider may use (AR-51, B-02, ADR 0102).
* :mod:`papaia_flow_contract.ingress`: Flow side of the contract on PostgreSQL.
* :mod:`papaia_flow_contract.registry`: registry, lease assignment, poll planning.
* :mod:`papaia_flow_contract.consumer`: one run per accepted event.
* :mod:`papaia_flow_contract.app`: HTTP binding of the Flow side.
"""
