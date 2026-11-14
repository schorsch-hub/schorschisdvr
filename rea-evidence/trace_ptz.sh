#!/bin/bash
cd /a0/usr/workdir/rea
export REA_JADX_MCP_JAR="$HOME/.local/share/rea/android/jadx-headless-mcp-0.7.1-all.jar"
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64
export PATH="$JAVA_HOME/bin:$PATH"
: > /tmp/rea_trace.log
{
  echo "### trace MSG_PTZ_REQ"
  timeout 400 rea trace-android-references base.apk com.p2p.MSG_PTZ_REQ --json 2>>/tmp/rea_trace.log
  echo "exit=$?"
} >> /tmp/rea_trace.log
# lokale Klassensuche: wer referenziert MSG_PTZ
echo '=== lokale DEX-Suche: Klassen mit MSG_PTZ ===' >> /tmp/rea_trace.log
python3 - <<'PYEOF' >> /tmp/rea_trace.log 2>&1
import re
found=set()
for f in ['classes.dex','classes2.dex','classes3.dex','classes4.dex']:
    d=open('/a0/usr/workdir/rea/'+f,'rb').read()
    for m in re.finditer(rb'L[a-zA-Z0-9_/$]{3,120};', d):
        s=m.group().decode('ascii')
        if 'MSG_PTZ' in s:
            found.add(s)
print('MSG_PTZ Typ-Deskriptoren (%d):'%len(found))
for s in sorted(found)[:30]: print('  ',s)
# p2p package klassen
p2p=set()
for f in ['classes.dex','classes2.dex','classes3.dex','classes4.dex']:
    d=open('/a0/usr/workdir/rea/'+f,'rb').read()
    for m in re.finditer(rb'L(com/p2p/[A-Za-z0-9_$]{1,80});', d):
        p2p.add(m.group(1).decode('ascii'))
print('com.p2p Klassen (%d):'%len(p2p))
for s in sorted(p2p)[:60]: print('  ',s)
PYEOF
echo 'TRACE_DONE' >> /tmp/rea_trace.log
