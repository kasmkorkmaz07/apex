"""Independent correction screen; never changes the existing receipt database."""
import csv
import io
import re
import threading
from decimal import Decimal
from datetime import datetime
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from zirve_duzeltme import reconcile

FIELDS = ('account','date','number','type','tax_id','name','debit','credit')
HEADER = 'Hesap\tTarih\tEvrak No\tBT\tVKN/TCKN\tÜnvan\tBorç\tAlacak'


def parse_table(text):
    rows = []
    for i, cols in enumerate(csv.reader(io.StringIO(text), delimiter='\t'), 1):
        if not cols or not any(c.strip() for c in cols) or cols[0] == 'Hesap':
            continue
        if len(cols) != 8:
            raise ValueError(f'Satır {i}: 8 sütun gerekli. Eksik alanları kontrol edin.')
        rows.append(dict(zip(FIELDS, (c.strip() for c in cols))))
    return rows


def suggest_lines(text):
    """Only recognizable complete rows; other OCR text remains in source pane."""
    result = []
    for line in text.splitlines():
        m = re.match(r'^\s*((?:770|153|191)(?:[ .]\d+)*)\s+(\d{2}[./]\d{2}[./]\d{4})\s+(\S+)\s+(\S+)\s+(\d{10,11})\s+(.+?)\s+(\d[\d.]*,\d{2})(?:\s+0,00)?\s*$', line)
        if m:
            a,d,n,t,v,name,amount = m.groups()
            result.append((a,d.replace('/','.'),n,t,v,name,amount,'0'))
        else:
            m = re.match(r'^\s*(320(?:[ .]\d+)*)\s+.*?\s+(\d[\d.]*,\d{2})\s*$', line)
            if m:
                result.append((m[1],'','','','','','0',m[2]))
    return result


def export_values(postings):
    """A-M purchase import; one row per document, fail closed for ambiguous rates."""
    result = []
    group = []
    for row in postings:
        if row['account'][:3] != '320':
            group.append(row)
            continue
        bases = [x for x in group if x['account'][:3] in ('770','153')]
        taxes = [x for x in group if x['account'][:3] == '191']
        if len({x['account'] for x in bases}) != 1 or len({x['account'] for x in taxes}) > 1:
            raise ValueError('Birden fazla matrah/KDV hesabı: ' + row['number'] + '. Otomatik aktarım durduruldu.')
        base = sum(x['debit'] for x in bases)
        vat = sum((x['debit'] for x in taxes), Decimal(0))
        possible = [r for r in (0,1,8,10,18,20) if abs(base*Decimal(r)/100-vat) <= Decimal('0.01')]
        if len(possible) != 1:
            raise ValueError('KDV oranı belirsiz veya çok oranlı belge: '+row['number'])
        if base + vat != row['credit']:
            raise ValueError('Belge toplamı eşleşmiyor')
        result.append([datetime.strptime(row['date'],'%d.%m.%Y').date(),row['number'],row['name'],
                       row['tax_id'],possible[0],float(base),float(vat),bases[0]['account'],
                       taxes[0]['account'] if taxes else '',row['account'],'',None,''])
        group = []
    if group or not result:
        raise ValueError('Eksik belge kapatma kaydı')
    return result


def save_excel(path, values):
    from openpyxl import Workbook
    from excel_save import save_workbook
    wb = Workbook()
    ws = wb.active
    ws.title = 'Genel_Alis_Aktarim'
    for row in values:
        ws.append(row)
        for c in (2,3,4,8,9,10,11,13):
            cell = ws.cell(ws.max_row,c)
            cell.data_type = 's'
            cell.number_format = '@'
        ws.cell(ws.max_row,1).number_format = 'dd.mm.yyyy'
        for c in (5,6,7):
            ws.cell(ws.max_row,c).number_format = '#,##0.00'
    save_workbook(wb,path)


def show(root):
    win = tk.Toplevel(root.winfo_toplevel())
    win.title('DÜZELTME – Zirve geçmiş dönem')
    win.geometry('1120x720')
    controls = ttk.Frame(win,padding=8)
    controls.pack(fill='x')
    year = tk.StringVar(value='2023')
    code = tk.StringVar()
    expected = tk.StringVar()
    for label,var,width in [('Yıl',year,6),('320 hesap kodu',code,15),('Kaynak fiş toplamı',expected,16)]:
        ttk.Label(controls,text=label).pack(side='left',padx=4)
        ttk.Entry(controls,textvariable=var,width=width).pack(side='left')
    status = tk.StringVar(value='Her seferinde tek kaynak muhasebe fişinin tüm ekranlarını yükleyin.')
    ttk.Label(win,textvariable=status,wraplength=1000).pack(fill='x',padx=8)
    panes = ttk.Panedwindow(win,orient='vertical')
    panes.pack(fill='both',expand=True,padx=8,pady=8)
    def area(title):
        f = ttk.LabelFrame(panes,text=title)
        panes.add(f,weight=1)
        t = tk.Text(f,wrap='none',undo=True)
        sy = ttk.Scrollbar(f,orient='vertical',command=t.yview)
        sx = ttk.Scrollbar(f,orient='horizontal',command=t.xview)
        t.configure(yscrollcommand=sy.set,xscrollcommand=sx.set)
        sy.pack(side='right',fill='y');sx.pack(side='bottom',fill='x');t.pack(fill='both',expand=True)
        return t
    raw = area('Yerel OCR kaynak metni – tüm satırları karşılaştırın')
    table = area('Düzenlenebilir tablo (TAB ayrımlı; Excel’den yapıştırılabilir)')
    table.insert('1.0',HEADER+'\n')
    confirmed = tk.BooleanVar(value=False)
    def changed(event=None):
        confirmed.set(False)
    table.bind('<KeyPress>',changed)
    for var in (year,code,expected):
        var.trace_add('write',lambda *_:changed())
    def load():
        files = filedialog.askopenfilenames(parent=win,filetypes=[('Ekran görüntüsü','*.png *.jpg *.jpeg *.bmp')])
        if not files:
            return
        confirmed.set(False)
        upload.configure(state='disabled')
        save.configure(state='disabled')
        status.set('Yerel OCR çalışıyor...')
        def worker():
            from PIL import Image
            from ocr_local import _read_pil
            chunks = []
            for f in files:
                try:
                    with Image.open(f) as im:
                        chunks.append((f,_read_pil(im.convert('RGB'))))
                except Exception as exc:
                    chunks.append((f,'OCR hatası: '+str(exc)))
            return chunks
        import queue
        q = queue.Queue()
        def run():
            try:q.put((worker(),None))
            except Exception as e:q.put(([],str(e)))
        def poll():
            try:chunks,error = q.get_nowait()
            except queue.Empty:
                win.after(100,poll);return
            for f,txt in chunks:
                raw.insert('end','\n--- '+f+' ---\n'+txt+'\n')
                for cells in suggest_lines(txt):
                    table.insert('end','\t'.join(cells)+'\n')
            status.set(error or 'OCR tamamlandı. Eksik ve yinelenen satırları kaynakla karşılaştırıp düzeltin; toplamı girin.')
            upload.configure(state='normal');save.configure(state='normal')
        threading.Thread(target=run,daemon=True).start()
        win.after(100,poll)
    def export():
        try:
            if not confirmed.get():
                raise ValueError('Önce tüm satırları kaynakla karşılaştırıp onaylayın.')
            rows = parse_table(table.get('1.0','end'))
            postings = reconcile(rows,expected.get(),year.get(),code.get().strip())
            values = export_values(postings)
            if not messagebox.askyesno('Aktarım kontrolü',f'{len(values)} belge. Toplam {expected.get()} TL. Excel oluşturulsun mu?',parent=win):
                return
            path = filedialog.asksaveasfilename(parent=win,defaultextension='.xlsx',filetypes=[('Excel','*.xlsx')])
            if path:
                save_excel(path,values)
                status.set('Excel kaydedildi. Zirve önizlemesinde tek belge/320 ve toplamları kontrol edin.')
        except Exception as e:
            messagebox.showerror('Düzeltme kontrolü',str(e),parent=win)
    footer = ttk.Frame(win,padding=8);footer.pack(fill='x')
    upload = ttk.Button(footer,text='Ekran görüntülerini yükle',command=load);upload.pack(side='left')
    ttk.Checkbutton(footer,text='Tüm satırları, tekrarları ve belge bilgilerini kontrol ettim',variable=confirmed).pack(side='left',padx=8)
    save = ttk.Button(footer,text='Onayla ve Excel oluştur',command=export);save.pack(side='right')
    return win
