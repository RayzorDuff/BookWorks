-- Preserve AI-assistance markings across BookWorks output formats.
function Div(element)
  if not element.classes:includes('ai-assisted') then
    return nil
  end

  if FORMAT:match('docx') then
    element.attributes['custom-style'] = 'AI Assisted Prose'
    return element
  end

  if FORMAT:match('latex') then
    local blocks = {}
    for _, block in ipairs(element.content) do
      if block.t == 'Para' or block.t == 'Plain' then
        table.insert(blocks, pandoc.RawBlock('latex',
          '\\par\\noindent\\colorbox{yellow!20}{%\n' ..
          '\\begin{minipage}{\\dimexpr\\linewidth-2\\fboxsep}\\setlength{\\parindent}{0pt}'))
        table.insert(blocks, block)
        table.insert(blocks, pandoc.RawBlock('latex', '\\end{minipage}}\\par'))
      else
        table.insert(blocks, block)
      end
    end
    return blocks
  end

  return element
end

function Span(element)
  if not element.classes:includes('ai-assisted') then
    return nil
  end

  if FORMAT:match('docx') then
    element.attributes['custom-style'] = 'AI Assisted Inline'
    return element
  end

  if FORMAT:match('latex') then
    -- A single colorbox cannot wrap and can protrude beyond the page when a
    -- highlighted addition contains a sentence. Box each non-space inline
    -- independently and preserve ordinary spaces as TeX break opportunities.
    -- Zero fboxsep keeps adjacent character-level boxes from creating gaps.
    local inlines = {}
    for _, inline in ipairs(element.content) do
      if inline.t == 'Space' or inline.t == 'SoftBreak' or inline.t == 'LineBreak' then
        table.insert(inlines, inline)
      else
        table.insert(inlines, pandoc.RawInline('latex',
          '{\\setlength{\\fboxsep}{0pt}\\colorbox{yellow!20}{'))
        table.insert(inlines, inline)
        table.insert(inlines, pandoc.RawInline('latex', '}}'))
      end
    end
    return inlines
  end

  return element
end
