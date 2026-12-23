// Node-RED Function · synthetic signals only
const mode = (msg.req && msg.req.query && msg.req.query.scenario) || msg.payload || "normal";
if (!["normal","alarm","offline"].includes(mode)) {
    msg.statusCode = 400;
    msg.payload = {error:"normal | alarm | offline"};
    return msg;
}
const t = Date.now();
const temp = mode==="offline" ? null : mode==="alarm" ? 88 : 52+Math.sin(t/8000)*4;
const values = [temp,5.1,68,22];
msg.payload = {
    source:"SIM", utc:new Date(t).toISOString(),
    ports:Array.from({length:8},(_,i)=>({
        port:i+1, value:i<4 ? values[i] : null,
        unit:["°C","bar","%","L/min"][i] || "",
        quality:i>=4?"UNUSED":values[i]===null?"BAD":"SIM"
    })),
    alarm:temp===null?"COMM":temp>=80?"HIGH":"OK"
};
return msg;
