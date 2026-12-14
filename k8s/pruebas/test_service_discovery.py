"""Pruebas del ensayo con API, gateways y reloj simulados."""

from contextlib import ExitStack
from concurrent.futures import Future
import json
import subprocess
from unittest import TestCase
from unittest.mock import patch

import service_discovery as discovery


def endpoint(name, ready=True, terminating=False):
    return {"targetRef": {"kind": "Pod", "name": name},
            "conditions": {"ready": ready, "terminating": terminating}}


class Lab:
    origin = "https://pc-a.laboratorio.ts.net:30443"
    ip = "10.43.0.23"
    game = "22222222-2222-4222-8222-222222222222"

    def __init__(self, interrupt=False, designated=True):
        self.interrupt = interrupt
        self.designated = designated
        self.scales = []
        self.pods = ["a", "old-2", "old-3"]
        self.time = 0
        self.client_logs = []
        self.result = {"endpoints": [], "http": {"web": [], "movil": []}}

    def clock(self):
        self.time += 0.05
        return self.time

    def wait(self, observe, duration, phase):
        for _ in range(4):
            for log in self.client_logs:
                log.append({"start": self.clock(), "end": self.clock(), "status": 200 if self.pods else 503,
                            "same_game": bool(self.pods), "code": None if self.pods else "SERVICES_UNAVAILABLE"})
            result = observe()
            if result:
                return result
        raise AssertionError(phase)

    def submit(self, follow, host, port, path, auth, game, stop, samples):
        self.client_logs.append(samples)
        future = Future()
        future.set_result(None)
        return future

    def kubectl(self, args, **kwargs):
        if args[:6] != ["kubectl", "--context", "laboratorio", "--namespace", "insightfulgames", "--request-timeout=15s"]:
            raise AssertionError("El ensayo debe especificar el contexto y namespace")
        cmd = args[6:]
        if cmd[0] == "scale":
            count = int(cmd[-1].split("=")[1])
            self.scales.append(count)
            sequence = [["a"], ["a", "b"], ["b"], ["b", "c"], [], ["d", "e", "f"]]
            if self.interrupt and len(self.scales) == 2:
                raise KeyboardInterrupt
            self.pods = ["d", "e", "f"] if count == 3 else sequence[len(self.scales) - 1]
            response = {}
        elif cmd[0] == "exec":
            response = self.ip if cmd[1].startswith("deployment/") else "True"
        elif cmd[0] == "annotate":
            response = {}
        else:
            node = lambda name: {"metadata": {"name": name}, "status": {"podIP": "10.42.0.11",
                                 "conditions": [{"type": "Ready", "status": "True"}]}}
            responses = {
                "namespace": {"metadata": {"labels": {"testing.insightfulgames/discovery":
                                                     str(self.designated).lower()}}},
                "configmap": {"data": {"WS_ALLOWED_ORIGINS": self.origin}},
                "deployment": {"spec": {"replicas": 3}, "status": {"availableReplicas": 3}},
                "service": {"spec": {"clusterIP": self.ip, "type": "ClusterIP"}},
                "endpointslices": {"items": [{"endpoints": [endpoint(name) for name in self.pods]}]},
                "pod": node(cmd[2]),
                "pods": {"items": [node(name) for name in (["web"] if cmd[-3].endswith(discovery.WEB) else self.pods)]},
            }
            response = responses[cmd[1]]
        raw = response if isinstance(response, str) else json.dumps(response)
        return subprocess.CompletedProcess(args, 0, stdout=raw)

    def execute(self):
        with ExitStack() as stack:
            for name, replacement in (("monotonic", self.clock), ("sleep", lambda seconds: None),
                                      ("wait_for", self.wait), ("request", lambda *args: (201, {"gameId": self.game}))):
                stack.enter_context(patch.object(discovery, name, replacement))
            stack.enter_context(patch.object(discovery.subprocess, "run", self.kubectl))
            workers = stack.enter_context(patch.object(discovery, "ThreadPoolExecutor")).return_value.__enter__.return_value
            workers.submit.side_effect = self.submit
            return discovery.run("laboratorio", self.origin, "sesion.sintetica.deprueba", self.result)


class DiscoveryTests(TestCase):
    def test_endpointslices_ignore_unready_and_terminating_endpoints(self):
        slices = {"items": [
            {"endpoints": [endpoint("a"), endpoint("unready", ready=False)]},
            {"endpoints": [endpoint("a"), endpoint("b"), endpoint("terminating", terminating=True)]},
        ]}
        self.assertEqual(discovery.available(slices), {"a", "b"})

    def test_interval_classification_preserves_sampling_uncertainty(self):
        for observed, verdict in (((13, 14), "cumple"), ((17, 18), "excede"), ((15, 16), "indeterminado")):
            with self.subTest(observed=observed):
                self.assertEqual(discovery.latency((10, 11), observed)["criterio"], verdict)

    def test_reaches_new_backend_and_restores_baseline(self):
        lab = Lab()
        self.assertTrue(lab.execute())
        self.assertEqual(lab.scales, [1, 2, 1, 2, 0, 3])
        self.assertTrue(lab.result["sin_endpoints_503"])
        self.assertTrue(lab.result["alta_atendio_en_solitario"])
        self.assertEqual(lab.result["restaurado"], ["d", "e", "f"])

    def test_restores_baseline_after_interruption(self):
        lab = Lab(interrupt=True)
        with self.assertRaises(KeyboardInterrupt):
            lab.execute()
        self.assertEqual(lab.scales, [1, 2, 3])
        self.assertEqual(lab.result["restaurado"], ["d", "e", "f"])

    def test_requires_an_explicit_lab_label_before_changing_replicas(self):
        lab = Lab(designated=False)
        with self.assertRaisesRegex(RuntimeError, "namespace marcado"):
            lab.execute()
        self.assertEqual(lab.scales, [])
