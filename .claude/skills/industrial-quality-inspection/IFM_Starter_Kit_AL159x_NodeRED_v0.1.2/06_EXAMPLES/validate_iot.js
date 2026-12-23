// Node-RED Function: validate one response before a downstream decoder.
// Set msg.expectedCid from the pending transaction before making the request.
const p = msg.payload;
if (msg.statusCode !== 200 || !p || p.code !== 200 ||
    !Number.isInteger(msg.expectedCid) || msg.expectedCid < 1 ||
    msg.expectedCid > 32767 || p.cid !== msg.expectedCid ||
    !p.data || p.data.value == null) {
    msg.payload={quality:"BAD",value:null};
} else {
    msg.payload={quality:"RAW",value:p.data.value};
}
return msg;
