"""Adapter boundary. IoT Core GETs follow the existing CR1140/CR1142 clients.

This initial adapter reads identity and raw process bytes. It does not infer
engineering values or claim compatibility with every IO-Link master.
"""
import http.client,ipaddress,json,math,re,threading,time

class IoTCoreReadOnly:
    def __init__(self,config,factory=http.client.HTTPConnection):
        self.config=config;self.ip=str(ipaddress.IPv4Address(config['ip']));self.cid=0;self.factory=factory;self.connection=None;self.lock=threading.RLock()
        if config['mac_path'] not in ('/iotsetup/network/macaddress','/fieldbussetup/network/macaddress'):raise ValueError('Ruta MAC requiere validación del modelo')
    def close(self):
        if self.connection:self.connection.close();self.connection=None
    def get(self,path):
        # A finite read allowlist. A POST is the IoT Core envelope, not setdata.
        fixed=('/deviceinfo/productcode','/deviceinfo/serialnumber',self.config['mac_path'])
        valid=path in fixed or re.fullmatch(r'/iolinkmaster/port\[[1-8]\]/(?:mode|iolinkdevice/(?:status|productname|serial|vendorid|deviceid|pdin))',path)
        if not valid:raise ValueError('Operación fuera de la lista de lectura')
        with self.lock:
            self.cid=self.cid%32767+1
            q=dict(code='request',cid=self.cid,adr=path+'/getdata')
            if self.connection is None:self.connection=self.factory(self.ip,timeout=2)
            try:
                self.connection.request('POST','/',json.dumps(q).encode(),{'Content-Type':'application/json'})
                r=self.connection.getresponse();raw=r.read(1_000_001)
                if r.status!=200 or len(raw)>1_000_000:raise ValueError('Respuesta HTTP inválida')
                data=json.loads(raw)
                if data.get('cid')!=self.cid or data.get('code')!=200:raise ValueError('Respuesta IoT Core inválida')
                return data['data']['value']
            except Exception:self.close();raise
    def identity(self):
        got=(self.get('/deviceinfo/productcode'),self.get('/deviceinfo/serialnumber'),str(self.get(self.config['mac_path'])).lower())
        want=(self.config['model'],self.config['serial'],self.config['mac'].lower())
        if got!=want:raise ValueError('El maestro no coincide con el equipo registrado')
        return got
    def read(self):
        self.identity();result=[]
        for n in range(1,self.config['ports']+1):
            base='/iolinkmaster/port[%d]/'%n;status=self.get(base+'iolinkdevice/status')
            p=dict(port=n,label='Puerto %d'%n,status=status,mode=self.get(base+'mode'),value=None,unit='',raw=None,
                   model=None,serial=None,quality='Sin sensor operativo',cached=False)
            if status==2:
                for name,leaf in [('model','productname'),('serial','serial'),('vendorid','vendorid'),('deviceid','deviceid'),('raw','pdin')]:p[name]=self.get(base+'iolinkdevice/'+leaf)
                try:bytes.fromhex(p['raw'])
                except (ValueError,TypeError):raise ValueError('PDI hexadecimal inválido en puerto%d'%n)
                p['quality']='Bytes reales; mapa de sensor pendiente'
            result.append(p)
        return result

