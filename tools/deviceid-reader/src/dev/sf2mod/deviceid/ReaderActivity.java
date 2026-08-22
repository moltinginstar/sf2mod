package dev.sf2mod.deviceid;

import android.app.Activity;
import android.os.Bundle;
import android.provider.Settings;
import android.util.Log;

import java.io.File;
import java.io.FileOutputStream;

/**
 * Prints this app's Settings.Secure.ANDROID_ID.
 *
 * ANDROID_ID is HmacSHA256(per-user secret, signing certs)[:16] and does not
 * depend on the package name, so this value is identical for every app signed
 * with the same key on this device -- including a re-signed Shadow Fight 2.
 */
public final class ReaderActivity extends Activity {
  private static final String TAG = "SF2MOD_DEVICE_ID";

  @Override
  protected void onCreate(Bundle state) {
    super.onCreate(state);
    String androidId = "";
    try {
      androidId = Settings.Secure.getString(getContentResolver(), Settings.Secure.ANDROID_ID);
    } catch (Throwable t) {
      Log.e(TAG, "read failed", t);
    }
    if (androidId == null) {
      androidId = "";
    }
    Log.i(TAG, "ANDROID_ID=" + androidId);
    try {
      File dir = getExternalFilesDir(null);
      if (dir != null) {
        dir.mkdirs();
        FileOutputStream out = new FileOutputStream(new File(dir, "android_id.txt"));
        out.write((androidId + "\n").getBytes("UTF-8"));
        out.close();
      }
    } catch (Throwable t) {
      Log.e(TAG, "write failed", t);
    }
    finish();
  }
}
