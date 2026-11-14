package net.ajcloud.wansviewplus.support.core.video;

import com.alipay.sdk.m.n.c;
import com.meizu.cloud.pushsdk.constants.SerializeConstants;
import com.p2p.AppAPI;
import com.p2p.AppProtocolClient;
import com.p2p.MSG_CHG_VIDEO_QUALITY_REQ;
import com.p2p.MSG_DBL_SENSOR1_LSFOCUS;
import com.p2p.MSG_PET_PLAY_SET;
import com.p2p.MSG_PTZ_REQ;
import com.p2p.MSG_VIDEO_START;
import com.qiniu.android.collect.ReportItem;
import defpackage.f4c;
import defpackage.wn1;
import java.util.Arrays;
import kotlin.Metadata;

/* JADX INFO: compiled from: r8-map-id-21e222e801990e1c1fdd12ad7dd3ac76cc9b249a29d16475a786c392fe32507d */
/* JADX INFO: loaded from: classes4.dex */
@Metadata(d1 = {"\u00000\n\u0002\u0018\u0002\n\u0002\u0010\u0000\n\u0002\b\u0003\n\u0002\u0010\b\n\u0000\n\u0002\u0010\u000e\n\u0002\b\u0003\n\u0002\u0010\u0005\n\u0002\b\b\n\u0002\u0010\u0012\n\u0002\b\u001a\n\u0002\u0018\u0002\n\u0000\bÇ\u0002\u0018\u00002\u00020\u0001B\t\b\u0002¢\u0006\u0004\b\u0002\u0010\u0003J2\u0010\u0004\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u00072\u0006\u0010\t\u001a\u00020\u00052\u0006\u0010\n\u001a\u00020\u000b2\u0006\u0010\f\u001a\u00020\u000bJ\u001a\u0010\r\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010\u000e\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010\u000f\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010\u0010\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010\u0011\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J*\u0010\u0012\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u00072\u0006\u0010\u0013\u001a\u00020\u00142\u0006\u0010\u0015\u001a\u00020\u0005J\"\u0010\u0016\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u00072\u0006\u0010\t\u001a\u00020\u0005J4\u0010\u0017\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u00072\u0006\u0010\u0018\u001a\u00020\u00052\u0006\u0010\u0019\u001a\u00020\u00052\b\b\u0002\u0010\u001a\u001a\u00020\u0005J\"\u0010\u001b\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u00072\u0006\u0010\u001c\u001a\u00020\u0005J\u001a\u0010\u001d\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\"\u0010\u001e\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u00072\u0006\u0010\u001f\u001a\u00020\u0007J\"\u0010 \u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u00072\u0006\u0010!\u001a\u00020\u0005J\u001a\u0010\"\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010#\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010$\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010%\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010&\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010'\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010(\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010)\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J\u001a\u0010*\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007J*\u0010+\u001a\u00020\u00052\u0006\u0010\u0006\u001a\u00020\u00072\u0006\u0010,\u001a\u00020\u00052\u0006\u0010-\u001a\u00020\u00052\n\b\u0002\u0010\b\u001a\u0004\u0018\u00010\u0007Ê\u0001\f\b/\u0012\b\b0\u0012\u0004\b\u0003\u0010\u0002¨\u0006."}, d2 = {"Lnet/ajcloud/wansviewplus/support/core/video/CameraCmdUtil;", "", "<init>", "()V", "videoStart", "", "deviceId", "", "subDevID", ReportItem.LogTypeQuality, "sensor", "", "sensor2", "videoStop", "audioStart", "audioStop", "talkStart", "talkStop", "talkData", "data", "", "size", "changeQuality", "ptcControl", "action", "ontStep", "cameraIndex", "changeFocus", "focus", "getFocus", "startLullabyPlay", c.e, "setLullabyVoice", "voiceValue", "getLullabyPlaying", "setLullabyNext", "setLullabyPre", "setLullabyPause", "setLullabyResume", "getLullabyPlayInfo", "upDateTFCardStatus", "startPetPlayAuto", "getPetPlayParam", "setPetPlayParam", "leftSpeed", "rightSpeed", "app", "Landroidx/compose/runtime/internal/StabilityInferred;", SerializeConstants.PARAMS}, k = 1, mv = {2, 4, 0}, xi = 48)
public final class CameraCmdUtil {
    public static final int $stable = 0;
    public static final CameraCmdUtil INSTANCE = new CameraCmdUtil();

    private CameraCmdUtil() {
    }

    public static /* synthetic */ int audioStart$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.audioStart(str, str2);
    }

    public static /* synthetic */ int audioStop$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.audioStop(str, str2);
    }

    public static /* synthetic */ int changeFocus$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, int i2, Object obj) {
        if ((i2 & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.changeFocus(str, str2, i);
    }

    public static /* synthetic */ int changeQuality$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, int i2, Object obj) {
        if ((i2 & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.changeQuality(str, str2, i);
    }

    public static /* synthetic */ int getFocus$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.getFocus(str, str2);
    }

    public static /* synthetic */ int getLullabyPlayInfo$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.getLullabyPlayInfo(str, str2);
    }

    public static /* synthetic */ int getLullabyPlaying$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.getLullabyPlaying(str, str2);
    }

    public static /* synthetic */ int getPetPlayParam$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.getPetPlayParam(str, str2);
    }

    public static /* synthetic */ int ptcControl$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, int i2, int i3, int i4, Object obj) {
        if ((i4 & 2) != 0) {
            str2 = null;
        }
        String str3 = str2;
        if ((i4 & 16) != 0) {
            i3 = 0;
        }
        return cameraCmdUtil.ptcControl(str, str3, i, i2, i3);
    }

    public static /* synthetic */ int setLullabyNext$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.setLullabyNext(str, str2);
    }

    public static /* synthetic */ int setLullabyPause$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.setLullabyPause(str, str2);
    }

    public static /* synthetic */ int setLullabyPre$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.setLullabyPre(str, str2);
    }

    public static /* synthetic */ int setLullabyResume$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.setLullabyResume(str, str2);
    }

    public static /* synthetic */ int setLullabyVoice$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, int i2, Object obj) {
        if ((i2 & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.setLullabyVoice(str, str2, i);
    }

    public static /* synthetic */ int setPetPlayParam$default(CameraCmdUtil cameraCmdUtil, String str, int i, int i2, String str2, int i3, Object obj) {
        if ((i3 & 8) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.setPetPlayParam(str, i, i2, str2);
    }

    public static /* synthetic */ int startLullabyPlay$default(CameraCmdUtil cameraCmdUtil, String str, String str2, String str3, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.startLullabyPlay(str, str2, str3);
    }

    public static /* synthetic */ int startPetPlayAuto$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.startPetPlayAuto(str, str2);
    }

    public static /* synthetic */ int talkData$default(CameraCmdUtil cameraCmdUtil, String str, String str2, byte[] bArr, int i, int i2, Object obj) {
        if ((i2 & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.talkData(str, str2, bArr, i);
    }

    public static /* synthetic */ int talkStart$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.talkStart(str, str2);
    }

    public static /* synthetic */ int talkStop$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.talkStop(str, str2);
    }

    public static /* synthetic */ int upDateTFCardStatus$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.upDateTFCardStatus(str, str2);
    }

    public static /* synthetic */ int videoStart$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, byte b, byte b2, int i2, Object obj) {
        if ((i2 & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.videoStart(str, str2, i, b, b2);
    }

    public static /* synthetic */ int videoStop$default(CameraCmdUtil cameraCmdUtil, String str, String str2, int i, Object obj) {
        if ((i & 2) != 0) {
            str2 = null;
        }
        return cameraCmdUtil.videoStop(str, str2);
    }

    public final int audioStart(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, 260, null, 0, 127);
    }

    public final int audioStop(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, 262, null, 0, 127);
    }

    public final int changeFocus(String deviceId, String subDevID, int focus) {
        deviceId.getClass();
        byte[] bytes = MSG_DBL_SENSOR1_LSFOCUS.getBytes(focus);
        return AppAPI.sendMsg(deviceId, subDevID, 276, bytes, bytes.length, 127);
    }

    public final int changeQuality(String deviceId, String subDevID, int quality) {
        deviceId.getClass();
        byte[] bytes = MSG_CHG_VIDEO_QUALITY_REQ.getBytes(quality);
        return AppAPI.sendMsg(deviceId, subDevID, 270, bytes, bytes.length, 127);
    }

    public final int getFocus(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, 278, null, 0, 127);
    }

    public final int getLullabyPlayInfo(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_LULLABY_PLAY_INFO, null, 0, 127);
    }

    public final int getLullabyPlaying(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_LULLABY_PLAYING, null, 0, 127);
    }

    public final int getPetPlayParam(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_PET_PLAY_GET_PARAM, null, 0, 127);
    }

    public final int ptcControl(String deviceId, String subDevID, int action, int ontStep, int cameraIndex) {
        deviceId.getClass();
        byte[] bytes = MSG_PTZ_REQ.getBytes(action, ontStep);
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_PTZ_REQ, bytes, bytes.length, 127);
    }

    public final int setLullabyNext(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_LULLABY_PLAY_NEXT, null, 0, 127);
    }

    public final int setLullabyPause(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_LULLABY_PAUSE, null, 0, 127);
    }

    public final int setLullabyPre(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_LULLABY_PLAY_PREV, null, 0, 127);
    }

    public final int setLullabyResume(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_LULLABY_RESUME, null, 0, 127);
    }

    public final int setLullabyVoice(String deviceId, String subDevID, int voiceValue) {
        deviceId.getClass();
        byte[] bArr = new byte[20];
        Arrays.fill(bArr, (byte) 0);
        System.arraycopy(f4c.h(voiceValue), 0, bArr, 0, 4);
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_LULLABY_PLAY_VOLUME, bArr, 20, 127);
    }

    public final int setPetPlayParam(String deviceId, int leftSpeed, int rightSpeed, String subDevID) {
        deviceId.getClass();
        byte[] bytes = MSG_PET_PLAY_SET.INSTANCE.getBytes(leftSpeed, rightSpeed);
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_PET_PLAY_SET_PARAM, bytes, bytes.length, 127);
    }

    public final int startLullabyPlay(String deviceId, String subDevID, String name) {
        deviceId.getClass();
        name.getClass();
        byte[] bArr = new byte[80];
        byte[] bytes = name.getBytes(wn1.a);
        bytes.getClass();
        int length = bytes.length;
        for (int i = 0; i < length; i++) {
            bArr[i] = bytes[i];
        }
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_LULLABY_PLAY, bArr, 80, 127);
    }

    public final int startPetPlayAuto(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_PET_PLAY_START_AUTO, null, 0, 127);
    }

    public final int talkData(String deviceId, String subDevID, byte[] data, int size) {
        deviceId.getClass();
        data.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, 266, data, size, 127);
    }

    public final int talkStart(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_TALK_START, null, 0, 127);
    }

    public final int talkStop(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, 268, null, 0, 127);
    }

    public final int upDateTFCardStatus(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, AppProtocolClient.E_MSG_SDCARD_INFO_UPDATE, null, 0, 127);
    }

    public final int videoStart(String deviceId, String subDevID, int quality, byte sensor, byte sensor2) {
        deviceId.getClass();
        byte[] bytes = MSG_VIDEO_START.getBytes(quality, sensor, quality, sensor2, quality);
        return AppAPI.sendMsg(deviceId, subDevID, 256, bytes, bytes.length, 127);
    }

    public final int videoStop(String deviceId, String subDevID) {
        deviceId.getClass();
        return AppAPI.sendMsg(deviceId, subDevID, 258, null, 0, 127);
    }
}