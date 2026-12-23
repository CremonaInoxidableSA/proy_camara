"""Small offline examples. All offsets and scales must come from the device map."""
import math, sqlite3

def decode(raw, offset, size, order, signed, scale, bias=0, invalid=()):
    data=bytes.fromhex(raw)
    if offset<0 or size<1 or offset+size>len(data):raise ValueError('PDI length')
    n=int.from_bytes(data[offset:offset+size],order,signed=signed)
    return None if n in invalid else n*scale+bias

def pgn(identifier):
    if not 0<=identifier<2**29:raise ValueError('29-bit CAN ID required')
    group=(identifier>>8)&0x3ffff
    return group if (group>>8)&255>=240 else group&0x3ff00

def alarm(value, previous, low, high):
    if low>=high:raise ValueError('Invalid hysteresis')
    if value is None or not math.isfinite(value):return 'BAD'
    return 'HIGH' if value>=high or previous=='HIGH' and value>low else 'OK'

def append_sample(db, utc, tag, value, quality, limit=10000):
    if limit<1:raise ValueError('Invalid limit')
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS samples(id INTEGER PRIMARY KEY, utc TEXT, tag TEXT, value REAL, quality TEXT)')
        db.execute('INSERT INTO samples(utc,tag,value,quality) VALUES(?,?,?,?)',(utc,tag,value,quality))
        db.execute('DELETE FROM samples WHERE id <= (SELECT max(id)-? FROM samples)',(limit,))

if __name__=='__main__':
    print(decode('00FA',0,2,'big',False,.1),hex(pgn(0x18F00400)),alarm(85,'OK',75,80))
