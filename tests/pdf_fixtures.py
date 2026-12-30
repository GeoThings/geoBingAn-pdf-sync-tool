"""造測試用的最小 PDF——`extract_text()` 真的讀得出指定文字。

為什麼不用「假的 PDF bytes」：2026-12-30 之後，`download_pdf_list()` 會在採用候選
之前驗證「配不配得出建照號→網址」。只寫 `b'%PDF-1.7\\n...fake...'` 的測試會被那道
驗證擋下，而若為了讓測試過就去 patch 掉驗證，等於把這次事故要修的東西測掉了。

靠 ToUnicode CMap：`extract_text()` 就是用它把字元碼還原成 Unicode，所以用任何
標準字型搭一張對照表，就能讓中文被正確抽出來（實測 pypdf 讀回一模一樣的字串）。
"""
import io


def pdf_with_text(*pages: str) -> bytes:
    """回傳一份每頁各寫一行 `pages[i]` 的 PDF。至少要給一頁。"""
    assert pages, '至少要給一頁文字'
    objs, page_refs = [], []
    # 1=Catalog、2=Pages，之後每頁佔 3 個物件（Page／Contents／Font）＋1 個 CMap
    next_id = 3
    page_objs = []
    for text in pages:
        codes = [i + 1 for i in range(len(text))]
        hexstr = ''.join(f'{c:02X}' for c in codes)
        bfchar = '\n'.join(f'<{c:02X}> <{ord(ch):04X}>' for c, ch in zip(codes, text))
        cmap = (f"/CIDInit /ProcSet findresource begin\n12 dict begin begincmap\n"
                f"/CMapName /A def /CMapType 2 def\n"
                f"1 begincodespacerange <00> <FF> endcodespacerange\n"
                f"{len(codes)} beginbfchar\n{bfchar}\nendbfchar\n"
                f"endcmap CMapName currentdict /CMap defineresource pop end end")
        content = f"BT /F1 12 Tf 72 720 Td <{hexstr}> Tj ET"
        pid, cid, fid, mid = next_id, next_id + 1, next_id + 2, next_id + 3
        next_id += 4
        page_refs.append(f'{pid} 0 R')
        page_objs.append((
            pid, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                 f"/Resources << /Font << /F1 {fid} 0 R >> >> /Contents {cid} 0 R >>"))
        page_objs.append((cid, f"<< /Length {len(content)} >>\nstream\n{content}\nendstream"))
        page_objs.append((
            fid, f"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
                 f"/ToUnicode {mid} 0 R >>"))
        page_objs.append((mid, f"<< /Length {len(cmap)} >>\nstream\n{cmap}\nendstream"))

    objs.append((1, "<< /Type /Catalog /Pages 2 0 R >>"))
    objs.append((2, f"<< /Type /Pages /Kids [{' '.join(page_refs)}] /Count {len(pages)} >>"))
    objs.extend(page_objs)
    objs.sort(key=lambda o: o[0])

    out = io.BytesIO()
    out.write(b'%PDF-1.7\n')
    offsets = {}
    for num, body in objs:
        offsets[num] = out.tell()
        out.write(f'{num} 0 obj\n{body}\nendobj\n'.encode('utf-8'))
    xref = out.tell()
    out.write(f'xref\n0 {len(objs)+1}\n0000000000 65535 f \n'.encode())
    for num, _ in objs:
        out.write(f'{offsets[num]:010d} 00000 n \n'.encode())
    out.write(f'trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\n'
              f'startxref\n{xref}\n%%EOF\n'.encode())
    return out.getvalue()


#: 一份「長得像建照清單」的 PDF（含真實樣式的建照號）
PERMIT_LIST_PDF = pdf_with_text('114建字第0040號https://drive.google.com/drive/folders/AAA')
#: 一份「是 PDF 但不是清單」的 PDF——2026-12-30 誤抓的那種文件
NOT_THE_LIST_PDF = pdf_with_text('臺北市老舊公寓增設電梯問答集', '問：可以申請補助嗎？')
