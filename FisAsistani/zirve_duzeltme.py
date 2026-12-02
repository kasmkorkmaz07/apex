"""Zirve correction core. Input rows must be reviewed against source screenshots."""
from decimal import Decimal
from datetime import datetime
from collections import OrderedDict
import re


def money(value):
    s = str(value).strip()
    if ',' in s:
        s = s.replace('.', '').replace(',', '.')
    n = Decimal(s)
    if not n.is_finite() or n < 0 or n != n.quantize(Decimal('0.01')):
        raise ValueError('Geçersiz tutar: ' + s)
    return n


def reconcile(rows, expected_total, year, closing_code):
    """One original voucher per batch. Never guess missing identity or silently drop rows."""
    if not re.fullmatch(r'320(?:[ .][0-9]+)*', closing_code):
        raise ValueError('320 hesap kodu gerekli')
    docs = OrderedDict()
    total = Decimal(0)
    credits = Decimal(0)
    for row in rows:
        code = str(row['account']).strip()
        debit = money(row.get('debit') or '0')
        credit = money(row.get('credit') or '0')
        if code.split()[0].split('.')[0] == '320':
            if code != closing_code or debit or not credit:
                raise ValueError('Beklenmeyen 320 kaydı')
            credits += credit
            continue
        if not re.fullmatch(r'(770|153|191)(?:[ .][0-9]+)*', code) or credit or not debit:
            raise ValueError('Desteklenmeyen muhasebe satırı: ' + code)
        date = datetime.strptime(str(row['date']).strip(), '%d.%m.%Y').date()
        number = str(row['number']).strip()
        tax = str(row['tax_id']).strip()
        name = str(row['name']).strip()
        if date.year != int(year) or not number or not name or not re.fullmatch(r'[0-9]{10,11}', tax):
            raise ValueError('Belge tarihi, numarası veya kimliği kontrol edilmeli')
        key = (date, number, tax, str(row.get('type','')).strip())
        docs.setdefault(key, []).append(dict(row, account=code, debit=debit, credit=Decimal(0)))
        total += debit
    if not docs or total != money(expected_total) or credits != total:
        raise ValueError('Kaynak borç/alacak toplamı eşleşmiyor')
    output = []
    for key, lines in docs.items():
        if not any(x['account'][:3] in ('770','153') for x in lines):
            raise ValueError('Matrah satırı bulunamadı: ' + key[1])
        output.extend(lines)
        output.append(dict(lines[0], account=closing_code, debit=Decimal(0),
                           credit=sum(x['debit'] for x in lines)))
    return output
