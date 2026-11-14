#!/bin/bash
cd /a0/usr/workdir/rea
export REA_JADX_MCP_JAR="$HOME/.local/share/rea/android/jadx-headless-mcp-0.7.1-all.jar"
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64
export PATH="$JAVA_HOME/bin:$PATH"
: > /tmp/rea_inspect.log
declare -A CLASSES=(
  [PtzCtrlType]="net.ajcloud.wansviewplus.entity.camera.PtzCtrlType"
  [PtzControlView]="net.ajcloud.wansviewplus.main.device.function.controlView.PtzControlView"
  [MultiPtzView]="net.ajcloud.wansviewplus.support.customview.camera.MultiPtzView"
)
for k in PtzCtrlType PtzControlView MultiPtzView; do
  echo "### $k = ${CLASSES[$k]}" >> /tmp/rea_inspect.log
  timeout 420 rea inspect-android-class base.apk "${CLASSES[$k]}" --json > "cls_$k.json" 2>> /tmp/rea_inspect.log
  echo "exit=$? size=$(stat -c%s cls_$k.json 2>/dev/null || echo 0)" >> /tmp/rea_inspect.log
done
echo 'ALL_DONE' >> /tmp/rea_inspect.log
