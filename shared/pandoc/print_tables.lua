-- Collections may add layout rules in shared/pandoc/print_extensions.lua,
-- returning a table with optional figure(f) and header_space(label) functions.
local extension_path = os.getenv('BOOKWORKS_PANDOC_EXT')
local extension = extension_path and extension_path ~= '' and dofile(extension_path) or {}

-- Column shares are keyed by reader-visible headings, never publication order.
local layouts = {
  ['Property|Relationship to atlas|Parcel|Acres|Ownership window|Current status|Notes'] = {13,15,15,7,12,12,26},
  ['Property|Relationship|Target type|Target|Effective period|Confidence|Source-backed summary'] = {17,14,12,13,10,12,22},
  ['Structure|Type|Status|Key source-backed facts|Open questions'] = {15,14,10,42,19},
  ['Record|Summary|Key facts'] = {20,29,51},
  ['Record|Period|Operation type|Summary|Key facts|Sources'] = {14,10,14,22,26,14},
  ['ID|Display name|Structure type|Water source|County|Notes'] = {12,19,16,16,10,27},
  ['Date|Event|Type|Confidence|Summary|Source'] = {12,20,14,13,27,14},
  ['Map|County|Property|Parcel|Assessor description|Year built'] = {7,14,28,21,20,10},
  ['Map|County|Property|Parcel|Family ownership|Disposition'] = {7,14,25,20,18,16},
  ['Map|County / locality|Parcel|Approx. acres|Assessor / land-use context'] = {8,22,24,13,33},
  ['Parcel|Working role|Acres|Account type|Account|Buildings|Zoning'] = {20,20,11,15,14,11,9},
  ['Map|Parcel|Working role|Reported acres|Address / orientation'] = {8,21,25,14,32}
}
function Table(t)
  if not t.head.rows[1] then return end
  local names = {}
  for i,c in ipairs(t.head.rows[1].cells) do names[i] = pandoc.utils.stringify(c) end
  local widths = layouts[table.concat(names,'|')]
  if #names == 3 and (names[1]=='Edition' or names[1]=='Version') and names[2]=='Date' then
    widths = {20,23,57}
  end
  if widths and #widths == #t.colspecs then
    for i,w in ipairs(widths) do t.colspecs[i] = {t.colspecs[i][1],w/100} end
  end
  if FORMAT:match('latex') then
    local size = #names >= 6 and 'scriptsize' or 'small'
    return {pandoc.RawBlock('latex','\\begingroup\\'..size..'\\setlength{\\tabcolsep}{3pt}\\sloppy'),
            t, pandoc.RawBlock('latex','\\endgroup')}
  end
  return t
end

-- Keep parcel figures in reading order instead of floating into later properties.
function Figure(f)
  if extension.figure then f = extension.figure(f) end
  if FORMAT:match('latex') and f.identifier:match('^fig%-') and
     #f.content == 1 and #f.caption.long == 1 then
    return {pandoc.RawBlock('latex','\\par\\noindent\\begin{minipage}{\\linewidth}\\centering'),
            f.content[1],pandoc.RawBlock('latex','\\par\\small'),f.caption.long[1],
            pandoc.RawBlock('latex','\\end{minipage}\\par')}
  end
  return f
end

function Image(img)
  if FORMAT:match('latex') and img.src:match('%.svg$') then
    local path = pandoc.utils.sha1(img.src)..'.pdf'
    local pdf = pandoc.pipe('rsvg-convert',{'--format=pdf',img.src},'')
    pandoc.mediabag.insert(path,'application/pdf',pdf)
    img.src = path
    return img
  end
end

-- Reserve room for a parcel heading, its short description and satellite map.
function Header(h)
  local label = pandoc.utils.stringify(h)
  if not FORMAT:match('latex') then return end
  local space
  if label:match('^Parcel %d+ ') or (h.level == 2 and label:match('^%d+ [A-Za-z]')) then
    space = '6.9in'
  elseif label == 'Structure Inventory' or label == 'Agricultural Operations'
      or label == 'Related Property Catalog' or label == 'Headgate and Ditch Records' or label == 'Well Records' then
    space = '3.8in'
  elseif label:match('Catalog$') or label:match('Edition History$')
      or label == 'Parcel Inventory' then
    space = '2in'
  end
  if extension.header_space then space = extension.header_space(label) or space end
  if space then
    return {pandoc.RawBlock('latex',
      '\\par\\ifdim\\dimexpr\\pagegoal-\\pagetotal\\relax<'..space..'\\relax\\expandafter\\clearpage\\fi'), h}
  end
end
