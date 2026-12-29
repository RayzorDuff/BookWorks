/** Canva in-editor Design Editing API: read-only evidence exporter prototype.
 * Add this module to a Canva Apps SDK starter and invoke from a user-initiated button.
 * No session.sync(): it does NOT change the user's design.
 *
 * IMPORTANT: fontRef is a Canva font asset reference, not a portable font family.
 * The BookWorks importer rejects unresolved font families: mapping still needed.
 */
import { openDesign } from "@canva/design";

export async function collectCanvaStyleEvidence() {
  const evidence: Array<Record<string, unknown>> = [];
  await openDesign({ type: "all_pages" }, async (session) => {
    let pageNumber = 0;
    for (const ref of session.pageRefs.toArray()) {
      pageNumber++;
      if (ref.type !== "absolute") continue;
      await session.helpers.openPage(ref, async ({ page }) => {
        const background =
          page.background?.colorContainer?.ref?.type === "solid"
            ? page.background.colorContainer.ref.color : null;
        page.elements.forEach((element) => {
          if (element.type !== "text") return;
          evidence.push({
            page: pageNumber,
            background,
            top: element.top,
            left: element.left,
            width: element.width,
            height: element.height,
            // Rich-text regions preserve the actual available Canva styling.
            regions: element.text.readTextRegions().map((region) => ({
              text: region.text,
              formatting: region.formatting,
            })),
          });
        });
      });
    }
  });
  return { schema: "bookworks-canva-evidence-v1", elements: evidence };
}

// A Canva app UI may offer a JSON download or send the evidence to an authenticated
// BookWorks bridge. The bridge must map fontRefs and semantic roles before converting
// evidence into the stable bookworks-canva-elements-v1 importer schema.
