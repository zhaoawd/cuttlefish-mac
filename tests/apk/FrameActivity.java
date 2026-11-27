package dev.cuttlefish.cfctl.fixture;

import android.app.Activity;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.media.AudioManager;
import android.media.ToneGenerator;
import android.os.Bundle;
import android.os.SystemClock;
import android.view.MotionEvent;
import android.view.KeyEvent;
import android.view.View;
import android.view.WindowManager;

/** 可在整屏或次显示器运行的固定滚动、输入变色与帧序号测试。 */
public class FrameActivity extends Activity {
    private ToneGenerator tone;

    @Override protected void onDestroy() {
        if (tone != null) tone.release();
        super.onDestroy();
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (getIntent().getBooleanExtra("test_audio", false)) {
            tone = new ToneGenerator(AudioManager.STREAM_MUSIC, 70);
        }
        final boolean scroll = "scroll".equals(getIntent().getStringExtra("mode"));
        View content = new View(this) {
            final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
            final long start = SystemClock.uptimeMillis();
            int frame;
            int taps;

            @Override protected void onDraw(Canvas canvas) {
                canvas.drawColor((taps & 1) == 0 ? Color.BLACK : Color.BLUE);
                long offset = scroll ? (SystemClock.uptimeMillis() - start) / 4 : 0;
                int row = (int) (offset / 64);
                paint.setTextSize(32);
                paint.setColor(Color.WHITE);
                for (int y = 100 - (int) (offset % 64); y < getHeight() + 64; y += 64) {
                    canvas.drawText("Row " + row++, 32, y, paint);
                }
                int baseline = Math.min(180, getHeight() / 2);
                paint.setColor(Color.DKGRAY);
                canvas.drawRect(8, baseline - 36, 440, baseline + 6, paint);
                paint.setColor(Color.YELLOW);
                canvas.drawText("Frame " + ++frame + "   Input " + taps, 16, baseline, paint);
                if (scroll) postInvalidateOnAnimation();
            }

            @Override public boolean onTouchEvent(MotionEvent event) {
                if (event.getActionMasked() == MotionEvent.ACTION_DOWN) {
                    taps++;
                    if (tone != null) tone.startTone(ToneGenerator.TONE_DTMF_5, 1200);
                    if (getIntent().getBooleanExtra("trace_input", false)) {
                        android.util.Log.i("CfWindowInput", getPackageName() + " "
                                + getDisplay().getDisplayId() + " " + taps);
                    }
                    invalidate();
                }
                return true;
            }

            void trace(String kind) {
                if (getIntent().getBooleanExtra("trace_input", false)) {
                    android.util.Log.i("CfWindowAux", getPackageName() + " " + getDisplay().getDisplayId() + " " + kind);
                }
            }

            @Override public boolean onGenericMotionEvent(MotionEvent event) {
                if (event.getActionMasked() == MotionEvent.ACTION_SCROLL && event.getAxisValue(MotionEvent.AXIS_VSCROLL) != 0) {
                    trace("scroll");
                    return true;
                }
                return super.onGenericMotionEvent(event);
            }

            @Override public boolean onKeyDown(int key, KeyEvent event) {
                if (key == KeyEvent.KEYCODE_SPACE && event.getRepeatCount() == 0) {
                    trace("space");
                    taps++;
                    invalidate();
                    return true;
                }
                return super.onKeyDown(key, event);
            }
        };
        content.setFocusableInTouchMode(true);
        setContentView(content);
        content.requestFocus();
    }
}
