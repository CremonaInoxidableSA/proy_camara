import json, unittest
from iotcore import IoTCoreReadOnly
class FakeConnection:
    def __init__(self,memory,events):self.memory=memory;self.events=events;self.q=None
    def request(self,method,path,body,headers):self.q=json.loads(body);self.events.append(self.q)
    def getresponse(self):
        q=self.q
        class Response:
            status=200
            def read(s,n):return json.dumps(dict(cid=q['cid'],code=200,data=dict(value=self.memory[q['adr'][:-8]]))).encode()
        return Response()
    def close(self):pass

class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.events=[];self.mem={'/deviceinfo/productcode':'AL_TEST','/deviceinfo/serialnumber':'SER_TEST','/iotsetup/network/macaddress':'00:11:22:33:44:55'}
        for n in range(1,5):
            b='/iolinkmaster/port[%d]/'%n
            self.mem.update({b+'mode':3,b+'iolinkdevice/status':2 if n==1 else 0,b+'iolinkdevice/productname':'SENSOR_TEST',b+'iolinkdevice/serial':'SENSOR_SERIAL',b+'iolinkdevice/vendorid':42,b+'iolinkdevice/deviceid':123,b+'iolinkdevice/pdin':'00000000'})
        c=dict(ip='192.0.2.10',serial='SER_TEST',model='AL_TEST',mac='00:11:22:33:44:55',mac_path='/iotsetup/network/macaddress',ports=4)
        self.adapter=IoTCoreReadOnly(c,lambda *a,**kw:FakeConnection(self.mem,self.events))
    def test_raw_has_no_invented_units(self):p=self.adapter.read()[0];self.assertEqual(p['raw'],'00000000');self.assertIsNone(p['value']);self.assertEqual(p['unit'],'')
    def test_only_read_requests_sent(self):self.adapter.read();self.assertTrue(all(q['adr'].endswith('/getdata') for q in self.events))
    def test_wrong_identity_stops_sensor_read(self):
        self.mem['/deviceinfo/serialnumber']='other'
        with self.assertRaises(ValueError):self.adapter.read()
        self.assertFalse(any('/port[' in q['adr'] for q in self.events))
    def test_setdata_never_sent(self):
        for path in ('/firmware/reboot','/iolinkmaster/port[1]/mode/setdata','/iolinkmaster/port[1]/iolinkdevice/iolwriteacyclic'):
            with self.assertRaises(ValueError):self.adapter.get(path)
        self.assertEqual(self.events,[])
    def test_cid_wrap(self):self.adapter.cid=32767;self.adapter.identity();self.assertEqual(self.events[0]['cid'],1)
    def test_no_sensor_is_not_old_name(self):p=self.adapter.read()[1];self.assertIsNone(p['model']);self.assertIsNone(p['raw'])
    def test_invalid_hex_faults(self):
        self.mem['/iolinkmaster/port[1]/iolinkdevice/pdin']='invalid'
        with self.assertRaises(ValueError):self.adapter.read()
    def test_mac_path_not_free_command(self):
        c=dict(self.adapter.config,mac_path='/firmware/reboot')
        with self.assertRaises(ValueError):IoTCoreReadOnly(c)
