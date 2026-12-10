import json
import sys
import tempfile
from pathlib import Path

from django.test import TestCase


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from Parameter.models import Parameter, Site as ParameterSite
from Parameter.serializers import ParameterSerializer
from Target.models import Site as TargetSite, Target
from Target.serializers import TargetSerializer
from Workspace.models import Workspace
from taprepo_jsonl import export_jsonl


class JSONLWorkspaceScopeTests(TestCase):
    def test_export_omits_cross_workspace_many_to_many_relations(self):
        owner = Workspace.objects.create(name="export owner")
        foreign = Workspace.objects.create(name="foreign workspace")
        target = Target.objects.create(workspace=owner, address="owner.example")
        foreign_target_site = TargetSite.objects.create(workspace=foreign, address="foreign.example")
        target.SubSite.add(foreign_target_site)
        parameter = Parameter.objects.create(workspace=owner, name="account_id")
        foreign_parameter_site = ParameterSite.objects.create(workspace=foreign, address="foreign.example")
        parameter.site.add(foreign_parameter_site)

        self.assertEqual(TargetSerializer(target).data["SubSite"], [])
        self.assertEqual(ParameterSerializer(parameter).data["site"], [])

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "export.jsonl"
            result = export_jsonl(owner, output)
            self.assertEqual(result["records"], 2)
            rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]

        target_row = next(row for row in rows if row["record_type"] == "target")
        parameter_row = next(row for row in rows if row["record_type"] == "parameter")
        self.assertEqual(target_row["data"]["sites"], [])
        self.assertEqual(parameter_row["data"]["sites"], [])
