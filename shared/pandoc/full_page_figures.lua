-- Put explicitly marked map/figure divs on dedicated pages in paged outputs.
-- Adjacent full-page figures share the page break between them so we do not
-- create a blank page between consecutive figures.
--
-- LaTeX's ordinary figure float limits can otherwise split a tall map from a
-- following explanatory note: the paragraph remains on the dedicated page
-- while the figure floats to the next page.  For explicitly full-page figure
-- divs only, use an override placement specifier (`!htbp`) so LaTeX may keep
-- the figure at the dedicated-page insertion point even when it exceeds the
-- ordinary top-float fraction. This avoids adding a LaTeX package dependency.

local function page_break(format)
  if format:match('latex') then
    return pandoc.RawBlock('latex', '\\clearpage')
  end
  if format:match('docx') then
    return pandoc.RawBlock('openxml', '<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
  end
  -- HTML/print-HTML uses the .full-page-figure CSS break rules instead.
  return nil
end

local function latex_full_page_begin(format)
  if not format:match('latex') then
    return nil
  end
  return pandoc.RawBlock(
    'latex',
    '\\begingroup\\makeatletter\\def\\fps@figure{!htbp}\\makeatother'
  )
end

local function latex_full_page_end(format)
  if not format:match('latex') then
    return nil
  end
  return pandoc.RawBlock('latex', '\\endgroup')
end

function Pandoc(doc)
  local break_block = page_break(FORMAT)
  if not break_block then
    return doc
  end

  local blocks = pandoc.List()
  local already_at_new_page = false

  for _, block in ipairs(doc.blocks) do
    local is_full_page = block.t == 'Div' and block.classes:includes('full-page-figure')
    if is_full_page then
      if not already_at_new_page then
        blocks:insert(break_block)
      end
      local latex_begin = latex_full_page_begin(FORMAT)
      if latex_begin then
        blocks:insert(latex_begin)
      end
      blocks:insert(block)
      local latex_end = latex_full_page_end(FORMAT)
      if latex_end then
        blocks:insert(latex_end)
      end
      blocks:insert(page_break(FORMAT))
      already_at_new_page = true
    else
      blocks:insert(block)
      already_at_new_page = false
    end
  end

  doc.blocks = blocks
  return doc
end
