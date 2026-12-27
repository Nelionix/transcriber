package io.github.nelionix.transcriber;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.*;
import android.graphics.drawable.RippleDrawable;
import android.content.res.ColorStateList;
import android.view.View;
import android.widget.ImageButton;
import java.util.Locale;

/** The playhead, ruler and spools share one time source. Touch input uses a native SeekBar. */
final class TapeView extends View {
    private final Paint p=new Paint(Paint.ANTI_ALIAS_FLAG);
    private final float scale=getResources().getDisplayMetrics().density;
    private final int red,dim;
    private int time, duration, mark=-1;
    private boolean recording;
    private String clock=stamp(0);

    TapeView(Context context,int red,int dim) {
        super(context);
        this.red=red;
        this.dim=dim;
        p.setTypeface(Typeface.create("sans-serif-medium",Typeface.NORMAL));
        p.setStrokeCap(Paint.Cap.ROUND);
        setContentDescription(clock);
    }
    static String stamp(int ms) {
        int sec=ms/1000;
        return String.format(Locale.ROOT,"%d:%02d:%02d",sec/3600,sec/60%60,sec%60);
    }
    void position(int ms,int length,int marker,boolean live) {
        if(ms/1000!=time/1000) {
            clock=stamp(ms);
            setContentDescription(clock);
        }
        time=ms; duration=length; mark=marker; recording=live;
        invalidate();
    }
    @Override protected void onMeasure(int w,int h) {
        int width=MeasureSpec.getSize(w);
        setMeasuredDimension(width,Math.round(width*.76f+82*scale));
    }
    private void reel(Canvas canvas,float x,float y,float r,float angle) {
        canvas.save();
        canvas.translate(x,y);
        canvas.rotate(angle);
        p.setStyle(Paint.Style.STROKE);
        p.setStrokeWidth(.046f*r);
        canvas.drawCircle(0,0,r,p);
        p.setStrokeWidth(.094f*r);
        for(int i=0;i<3;i++) {
            canvas.drawLine(.28f*r,0,.78f*r,0,p);
            canvas.rotate(120);
        }
        p.setStyle(Paint.Style.FILL);
        canvas.drawCircle(0,0,.067f*r,p);
        canvas.restore();
    }
    @Override protected void onDraw(Canvas c) {
        float w=getWidth(),r=w*.236f,y=getHeight()-r-78*scale;
        float size=Math.min(w*.148f,58*scale);
        p.setColor(red);
        p.setTextSize(size);
        float center=(y-r)/2;
        c.drawText(clock,w*.012f,center-(p.ascent()+p.descent())*.5f,p);
        float angle=ValueAnimator.areAnimatorsEnabled()?(time%4800)*.075f:0;
        reel(c,w*.248f,y,r,-41+angle);
        reel(c,w*.752f,y,r,6+angle);
        int ticks=(int)(w/(5*scale));
        int length=recording?Math.max(60000,((time/60000)+1)*60000):duration;
        float head=length>0?(float)time/length:0;
        float line=getHeight()-22*scale;
        for(int i=0;i<=ticks;i++) {
            float frac=(float)i/ticks, x=scale*7+(w-14*scale)*frac;
            p.setColor(i==Math.round(head*ticks)?red:dim);
            p.setAlpha(frac<=head?240:126);
            p.setStrokeWidth(1.45f*scale);
            c.drawLine(x,line-(i%10==0?31:27)*scale,x,line-20*scale,p);
        }
        p.setColor(dim);
        p.setAlpha(96);
        p.setStrokeWidth(1.5f*scale);
        c.drawLine(scale*7,line,w-scale*7,line,p);
        p.setColor(red);
        if(mark>=0 && length>0) c.drawCircle(scale*7+(w-14*scale)*mark/length,line,3.8f*scale,p);
        if(recording) c.drawCircle(scale*7+(w-14*scale)*head,line,5*scale,p);
    }

    static final class Key extends ImageButton {
        static final int RECORD=0, STOP=1, PLAY=2, PAUSE=3, OPEN=4, MARK=5, SUN=6, MOON=7;
        private final Paint ink=new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Path path=new Path();
        private int symbol;
        Key(Context context,int icon,String name,int color,OnClickListener tap) {
            super(context);
            setSymbol(icon,name);
            setOnClickListener(tap);
            ink.setColor(color);
            ink.setStrokeCap(Paint.Cap.ROUND);
            ink.setStrokeJoin(Paint.Join.ROUND);
            setBackground(new RippleDrawable(ColorStateList.valueOf((color&0xffffff)|0x20000000),null,null));
        }
        void setSymbol(int icon,String name) {
            symbol=icon;
            setContentDescription(name);
            setTooltipText(name);
            invalidate();
        }
        @Override protected void onDraw(Canvas c) {
            float d=getResources().getDisplayMetrics().density;
            c.save();
            c.translate(getWidth()*.5f,getHeight()*.5f);
            c.scale(d,d);
            path.rewind();
            ink.setStrokeWidth(2);
            ink.setStyle(Paint.Style.FILL);
            switch(symbol) {
                case RECORD: c.drawCircle(0,0,14,ink); break;
                case STOP: c.drawRoundRect(-10,-10,10,10,2,2,ink); break;
                case PLAY: path.moveTo(-7,-12);path.lineTo(12,0);path.lineTo(-7,12);path.close();break;
                case PAUSE: c.drawRect(-8,-10,-3,10,ink);c.drawRect(3,-10,8,10,ink);break;
                case OPEN:
                    ink.setStyle(Paint.Style.STROKE);
                    path.moveTo(-12,-9);path.lineTo(-3,-9);path.lineTo(0,-6);
                    path.lineTo(12,-6);path.lineTo(12,9);path.lineTo(-12,9);path.close();
                    break;
                case MARK:
                    if(!isSelected()) ink.setStyle(Paint.Style.STROKE);
                    path.moveTo(-8,-11);path.lineTo(8,-11);path.lineTo(8,11);
                    path.lineTo(0,6);path.lineTo(-8,11);path.close();
                    break;
                case SUN:
                    ink.setStyle(Paint.Style.STROKE);
                    c.drawCircle(0,0,5,ink);
                    for(int i=0;i<8;i++){c.drawLine(0,9,0,11,ink);c.rotate(45);}
                    break;
                case MOON:
                    ink.setStyle(Paint.Style.STROKE);
                    path.moveTo(-2,-10);path.cubicTo(-17,-5,-7,16,6,8);path.lineTo(10,4);
                    path.cubicTo(1,6,-6,-2,-2,-10);path.close();
                    break;
            }
            c.drawPath(path,ink);
            c.restore();
        }
    }
}
