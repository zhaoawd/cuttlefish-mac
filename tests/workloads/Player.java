package dev.cuttlefish.benchmark;

import android.app.Activity;
import android.opengl.GLSurfaceView;
import android.net.Uri;
import android.os.Bundle;
import android.os.SystemClock;
import android.util.Log;
import android.view.Display;
import android.view.WindowManager;
import android.widget.VideoView;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.FloatBuffer;
import javax.microedition.khronos.egl.EGLConfig;
import javax.microedition.khronos.opengles.GL10;

public final class Player extends Activity {
    private GLSurfaceView surface;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        if (getIntent().getBooleanExtra("primary_only", false)
                && getDisplay().getDisplayId() != Display.DEFAULT_DISPLAY) {
            Log.i("CfWorkload", "secondary display declined");
            finish();
            return;
        }
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if ("video".equals(getIntent().getStringExtra("mode"))) {
            VideoView player = new VideoView(this);
            setContentView(player);
            player.setVideoURI(Uri.parse("android.resource://" + getPackageName() + "/raw/pattern"));
            player.setOnPreparedListener(media -> { media.setLooping(true); player.start(); });
            player.setOnInfoListener((media, what, extra) -> {
                if (what == android.media.MediaPlayer.MEDIA_INFO_VIDEO_RENDERING_START)
                    Log.i("CfWorkload", "video rendering");
                return false;
            });
        } else {
            surface = new GLSurfaceView(this);
            surface.setEGLConfigChooser(8,8,8,0,16,0);
            surface.setRenderer(new Scene());
            setContentView(surface);
        }
    }
    @Override public void onPause() { super.onPause(); if (surface != null) surface.onPause(); }
    @Override public void onResume() { super.onResume(); if (surface != null) surface.onResume(); }

    private static final class Scene implements GLSurfaceView.Renderer {
        final FloatBuffer vertices = ByteBuffer.allocateDirect(24 * 4)
                .order(ByteOrder.nativeOrder()).asFloatBuffer();
        final int[][] faces = {{0,1,3,2},{4,5,7,6},{0,1,4,5},{2,3,6,7},{0,2,4,6},{1,3,5,7}};
        final ByteBuffer indices = ByteBuffer.allocateDirect(24);
        final long start = SystemClock.elapsedRealtime();
        Scene() {
            for (int i=0; i<8; i++) {
                vertices.put((i&1)==0 ? -1f:1f).put((i&2)==0 ? -1f:1f).put((i&4)==0 ? -1f:1f);
            }
            vertices.position(0);
            for (int[] face : faces) for (int i : face) indices.put((byte)i);
        }
        public void onSurfaceCreated(GL10 gl, EGLConfig config) {
            gl.glEnable(GL10.GL_DEPTH_TEST);
            gl.glEnableClientState(GL10.GL_VERTEX_ARRAY);
            Log.i("CfWorkload","GL renderer " + gl.glGetString(GL10.GL_RENDERER));
        }
        public void onSurfaceChanged(GL10 gl, int w, int h) {
            gl.glViewport(0,0,w,h);
            float aspect = (float)w / h;
            gl.glMatrixMode(GL10.GL_PROJECTION);
            gl.glLoadIdentity();
            gl.glFrustumf(-aspect,aspect,-1,1,2,20);
            gl.glMatrixMode(GL10.GL_MODELVIEW);
        }
        public void onDrawFrame(GL10 gl) {
            gl.glClearColor(.09f,.13f,.17f,1);
            gl.glClear(GL10.GL_COLOR_BUFFER_BIT | GL10.GL_DEPTH_BUFFER_BIT);
            gl.glLoadIdentity();
            gl.glTranslatef(0,0,-5);
            gl.glRotatef((SystemClock.elapsedRealtime()-start)%6000 * .06f,1,2,1);
            gl.glVertexPointer(3,GL10.GL_FLOAT,0,vertices);
            for (int i=0; i<faces.length; i++) {
                gl.glColor4f((i+1)/6f,(6-i)/6f,(i%3)/2f,1);
                indices.position(i*4);
                gl.glDrawElements(GL10.GL_TRIANGLE_STRIP,4,GL10.GL_UNSIGNED_BYTE,indices);
            }
        }
    }
}
