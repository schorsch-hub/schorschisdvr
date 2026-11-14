package com.p2p;

import java.util.Arrays;

/* JADX INFO: compiled from: r8-map-id-21e222e801990e1c1fdd12ad7dd3ac76cc9b249a29d16475a786c392fe32507d */
/* JADX INFO: loaded from: classes4.dex */
public class MSG_PTZ_REQ {
    public static final int MY_LEN = 16;

    public static byte[] getBytes(int i, int i2, int i3) {
        byte[] bArr = new byte[16];
        Arrays.fill(bArr, (byte) 0);
        bArr[0] = (byte) i2;
        bArr[1] = (byte) i3;
        bArr[8] = (byte) i;
        return bArr;
    }

    public static byte[] getBytes(int i, int i2) {
        byte[] bArr = new byte[16];
        Arrays.fill(bArr, (byte) 0);
        bArr[0] = (byte) i;
        bArr[1] = (byte) i2;
        return bArr;
    }
}