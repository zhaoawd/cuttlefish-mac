package dev.cuttlefish.cfctl.fixture;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SystemClock;
import android.view.FrameMetrics;
import android.view.Window;
import java.util.ArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** 记录来宾应用窗口的帧指标。采样结束后分批返回原始记录。 */
public class FrameProbe extends Instrumentation {
    private Bundle options;

    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        options = arguments;
        start();
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        HandlerThread thread = new HandlerThread("frame-metrics");
        thread.start();
        Activity activity = null;
        int status = Activity.RESULT_CANCELED;
        try {
            int warmup = Integer.parseInt(options.getString("warmup", "30"));
            int seconds = Integer.parseInt(options.getString("seconds", "120"));
            String mode = options.getString("mode", "scroll");
            if (warmup < 0 || warmup > 300 || seconds < 1 || seconds > 300 ||
                    !("scroll".equals(mode) || "static".equals(mode))) {
                throw new IllegalArgumentException("Invalid benchmark options");
            }
            Intent intent = new Intent(getTargetContext(), FrameActivity.class)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK).putExtra("mode", mode);
            activity = startActivitySync(intent);
            Window window = activity.getWindow();
            Handler handler = new Handler(thread.getLooper());
            ArrayList<long[]> frames = new ArrayList<>();
            Window.OnFrameMetricsAvailableListener listener = (w, metrics, dropped) ->
                    frames.add(new long[]{
                        metrics.getMetric(FrameMetrics.INTENDED_VSYNC_TIMESTAMP),
                        metrics.getMetric(FrameMetrics.TOTAL_DURATION), dropped
                    });
            runOnMainSync(() -> window.addOnFrameMetricsAvailableListener(listener, handler));
            SystemClock.sleep(warmup * 1000L);
            long startNs = System.nanoTime();
            SystemClock.sleep(seconds * 1000L);
            long endNs = System.nanoTime();
            runOnMainSync(() -> window.removeOnFrameMetricsAvailableListener(listener));
            CountDownLatch drained = new CountDownLatch(1);
            handler.post(drained::countDown);
            if (!drained.await(5, TimeUnit.SECONDS)) throw new IllegalStateException("metrics timeout");

            StringBuilder batch = new StringBuilder();
            int count = 0;
            for (long[] frame : frames) {
                if (frame[0] < startNs || frame[0] >= endNs) continue;
                batch.append(frame[0]).append(',').append(frame[1]).append(',')
                        .append(frame[2]).append('|');
                if (++count % 100 == 0) sendBatch(batch);
            }
            if (batch.length() > 0) sendBatch(batch);
            result.putInt("count", count);
            result.putLong("elapsed_ns", endNs - startNs);
            runOnMainSync(() -> {
                result.putFloat("refresh_hz", window.getDecorView().getDisplay().getRefreshRate());
                result.putInt("width", window.getDecorView().getWidth());
                result.putInt("height", window.getDecorView().getHeight());
            });
            status = Activity.RESULT_OK;
        } catch (Exception e) {
            result.putString("error", e.toString());
        } finally {
            if (activity != null) runOnMainSync(activity::finish);
            thread.quitSafely();
            finish(status, result);
        }
    }

    private void sendBatch(StringBuilder batch) {
        Bundle data = new Bundle();
        data.putString("frames", batch.toString());
        sendStatus(1, data);
        batch.setLength(0);
    }
}
