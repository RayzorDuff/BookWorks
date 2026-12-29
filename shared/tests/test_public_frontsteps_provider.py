from __future__ import annotations

from email.message import Message
from pathlib import Path
import tempfile
import unittest

from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.public_frontsteps import PublicFrontStepsLibraryProvider


class FakeResponse:
    def __init__(self, body: bytes, url: str, content_type: str):
        self._body=body; self._url=url; self.status=200
        self.headers=Message(); self.headers["Content-Type"]=content_type
    def read(self): return self._body
    def geturl(self): return self._url
    def close(self): pass


class MappingOpener:
    def __init__(self, mapping): self.mapping=mapping; self.requests=[]
    def __call__(self, req, timeout):
        self.requests.append(req.full_url)
        value=self.mapping.get(req.full_url)
        if value is None: raise AssertionError(f"unexpected request {req.full_url}")
        return value


class PublicFrontStepsProviderTests(unittest.TestCase):
    folder="https://fploa.frontsteps.com/public/folders/example"
    doc="https://evercondo-app.s3.amazonaws.com/uploads/example/FPLOA_Covenants.pdf?sig=abc"

    def request(self, root: Path, **params):
        base={
            "folder_url":self.folder,
            "allowed_hosts":["fploa.frontsteps.com","evercondo-app.s3.amazonaws.com"],
            "selection_rules":[{"id":"covenants","title":"Declaration of Covenants","include_regex":r"(?i)covenants"}],
        }
        base.update(params)
        return AcquisitionRequest("acq-frontsteps","public-frontsteps-library","download_dataset",base,root)

    def test_archives_folder_and_selected_pdf(self):
        html=f'<html><a href="{self.doc}">Declaration of Covenants, Conditions, and Restrictions</a></html>'.encode()
        opener=MappingOpener({
            self.folder:FakeResponse(html,self.folder,"text/html"),
            self.doc:FakeResponse(b"%PDF-test",self.doc,"application/pdf"),
        })
        provider=PublicFrontStepsLibraryProvider(opener=opener)
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(self.request(Path(tmp)))
            self.assertEqual(result.status,"completed")
            self.assertEqual(result.metadata["selected_count"],1)
            self.assertTrue(any(p.name.startswith("folder-") for p in result.artifacts))
            self.assertTrue(any(p.parent.name=="selected" for p in result.artifacts))
            self.assertTrue(any(p.name.startswith("manifest-") for p in result.artifacts))

    def test_missing_required_document_is_partial(self):
        html=b"<html><body>No files</body></html>"
        opener=MappingOpener({self.folder:FakeResponse(html,self.folder,"text/html")})
        provider=PublicFrontStepsLibraryProvider(opener=opener)
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(self.request(Path(tmp)))
            self.assertEqual(result.status,"partial")
            self.assertEqual(result.metadata["missing_required_rule_ids"],["covenants"])

    def test_rejects_redirect_to_unlisted_host(self):
        html=f'<html><a href="{self.doc}">Covenants</a></html>'.encode()
        opener=MappingOpener({
            self.folder:FakeResponse(html,self.folder,"text/html"),
            self.doc:FakeResponse(b"%PDF-test","https://other.example/doc.pdf","application/pdf"),
        })
        provider=PublicFrontStepsLibraryProvider(opener=opener)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError,"non-allowlisted"):
                provider.execute(self.request(Path(tmp)))


    def test_discovers_folder_from_public_root(self):
        root="https://fploa.frontsteps.com/public/folders"
        current_folder="https://fploa.frontsteps.com/public/folders/current-ecc-id"
        html_root=f'<html><a href="/public/folders/current-ecc-id">ECC Building in the Park</a></html>'.encode()
        html_folder=f'<html><a href="{self.doc}">1 ECC Rules and Building Guidelines 2024.1</a></html>'.encode()
        opener=MappingOpener({
            root:FakeResponse(html_root,root,"text/html"),
            current_folder:FakeResponse(html_folder,current_folder,"text/html"),
            self.doc:FakeResponse(b"%PDF-test",self.doc,"application/pdf"),
        })
        provider=PublicFrontStepsLibraryProvider(opener=opener)
        with tempfile.TemporaryDirectory() as tmp:
            request=self.request(
                Path(tmp),
                folder_url=None,
                root_url=root,
                folder_name_regex=r"(?i)^ECC Building in the Park$",
                selection_rules=[{"id":"ecc","title":"ECC Rules","include_regex":r"(?i)ecc.*rules.*building.*guidelines"}],
            )
            result=provider.execute(request)
            self.assertEqual(result.status,"completed")
            self.assertEqual(result.metadata["resolved_folder_url"],current_folder)
            self.assertTrue(any(p.name.startswith("folder-index-") for p in result.artifacts))
            self.assertIn(root,opener.requests)
            self.assertIn(current_folder,opener.requests)

    def test_discovery_fails_closed_when_named_folder_is_absent(self):
        root="https://fploa.frontsteps.com/public/folders"
        opener=MappingOpener({root:FakeResponse(b"<html><body>No matching folder</body></html>",root,"text/html")})
        provider=PublicFrontStepsLibraryProvider(opener=opener)
        with tempfile.TemporaryDirectory() as tmp:
            request=self.request(
                Path(tmp),
                folder_url=None,
                root_url=root,
                folder_name_regex=r"(?i)^ECC Building in the Park$",
            )
            with self.assertRaisesRegex(ProviderError,"Could not locate FRONTSTEPS public folder"):
                provider.execute(request)

    def test_dry_run_is_network_free(self):
        def fail(*args,**kwargs): raise AssertionError("network should not be called")
        provider=PublicFrontStepsLibraryProvider(opener=fail)
        with tempfile.TemporaryDirectory() as tmp:
            request=self.request(Path(tmp))
            request=AcquisitionRequest(**{**request.__dict__,"dry_run":True})
            result=provider.execute(request)
            self.assertEqual(result.status,"completed")
            self.assertIn("Would inspect",result.message)


if __name__ == "__main__":
    unittest.main()
