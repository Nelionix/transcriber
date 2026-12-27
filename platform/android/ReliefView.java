package io.github.nelionix.transcriber;

import android.animation.ValueAnimator;
import android.content.Context;
import android.database.ContentObserver;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Rect;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.Settings;
import android.view.View;

/** A slowly shifting surface. Rows use perspective spacing and fixed lighting. */
final class ReliefView extends View {
    private static final int ROWS=62, TONES=16;
    private static final long PERIOD=32000L;
    private final Paint paint=new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Rect visible=new Rect();
    private final float density=getResources().getDisplayMetrics().density;
    private final float fog;
    private final long start=SystemClock.uptimeMillis();
    private final ContentObserver motion=new ContentObserver(new Handler(Looper.getMainLooper())) {
        @Override public void onChange(boolean selfChange) { invalidate(); }
    };
    private final int[] used=new int[TONES];
    private float[][] dots;
    private float[] base,drift,swell,brightness;
    private int count;
    private float depth;
    private boolean foreground;

    ReliefView(Context context,boolean dark) {
        super(context);
        setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
        paint.setColor(dark?0xfff7f3ed:0xff28221d);
        paint.setStrokeCap(Paint.Cap.ROUND);
        fog=dark?1f:.8f;
    }

    @Override protected void onAttachedToWindow() {
        super.onAttachedToWindow();
        getContext().getContentResolver().registerContentObserver(
            Settings.Global.getUriFor(Settings.Global.ANIMATOR_DURATION_SCALE),false,motion);
    }
    @Override protected void onDetachedFromWindow() {
        getContext().getContentResolver().unregisterContentObserver(motion);
        super.onDetachedFromWindow();
    }
    @Override public void onVisibilityAggregated(boolean shown) {
        super.onVisibilityAggregated(shown);
        if(shown) invalidate();
    }
    void setForegroundActive(boolean active) {
        foreground=active;
        if(active) invalidate();
    }
    private static float smooth(float x) {
        if(x<0) return 0;
        if(x>1) return 1;
        return x*x*(3-2*x);
    }
    @Override protected void onSizeChanged(int width,int height,int oldWidth,int oldHeight) {
        if(width<=0 || height<=0) return;
        float w=width/density;
        depth=Math.min(216,height/density);
        int limit=ROWS*((int)(w/3)+2);
        base=new float[2*limit];
        drift=new float[limit];
        swell=new float[limit];
        brightness=new float[limit];
        dots=new float[TONES][2*limit];
        count=0;
        for(int j=0;j<ROWS;j++) {
            double v=j/(ROWS-1.0),step=3.58*(.88+.34*v);
            for(double x=-54*v;x<w;x+=step) {
                if(x<0) continue;
                double u=x/w, a=9*u+3.1*v+.38, b=5.35*u-7.8*v+.34;
                double ridge=41*Math.sin(a)+34*Math.sin(b)+10*Math.cos(17.2*u-6.3*v+.7);
                double light=.5-.5*Math.cos(a+.2);
                base[2*count]=(float)x*density;
                base[2*count+1]=(float)(.33+.89*v-ridge/216);
                drift[count]=(float)(.071*Math.cos(a)-.039*Math.cos(b));
                swell[count]=(float)(.035*Math.sin(b)-.018*Math.sin(a));
                brightness[count]=(float)((.135+.54*light)*(.81+.19*Math.sin(b))*
                    (.60+.40*Math.sin(Math.PI*v)))*fog;
                count++;
            }
        }
        paint.setStrokeWidth(1.55f*density);
    }

    @Override protected void onDraw(Canvas canvas) {
        if(dots==null) return;
        boolean moving=foreground && ValueAnimator.areAnimatorsEnabled() && getLocalVisibleRect(visible);
        double angle=moving?2*Math.PI*((SystemClock.uptimeMillis()-start)%PERIOD)/PERIOD:0;
        float wave=(float)Math.sin(angle), swellWave=(float)Math.sin(angle*2);
        float h=depth*density,top=getHeight()-h;
        java.util.Arrays.fill(used,0);
        for(int n=0;n<count;n++) {
            float y=base[2*n+1]+wave*drift[n]+swellWave*swell[n];
            if(y<0||y>1) continue;
            int tone=Math.round(brightness[n]*smooth(6*y)*(TONES-1));
            if(tone==0) continue;
            int offset=used[tone];
            dots[tone][offset]=base[2*n];
            dots[tone][offset+1]=top+y*h;
            used[tone]+=2;
        }
        for(int tone=1;tone<TONES;tone++) {
            paint.setAlpha(255*tone/(TONES-1));
            if(used[tone]>0) canvas.drawPoints(dots[tone],0,used[tone],paint);
        }
        if(moving && visible.bottom>top) postInvalidateDelayed(50);
    }
}
