package io.github.nelionix.transcriber;

import android.content.Context;
import android.media.MediaPlayer;
import android.media.MediaRecorder;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import java.io.*;

/** All transport state belongs to the activity's main thread. */
final class Transport {
    interface Listener {
        void onState(String message);
        void onTime();
    }
    private final Context context;
    private final Listener listener;
    private final Handler timer=new Handler(Looper.getMainLooper());
    private MediaRecorder recorder;
    private MediaPlayer player;
    private long started;
    private File temporary;
    Uri clip;
    boolean ready,playing,unsaved;
    int position,duration,mark=-1;

    Transport(Context context,Listener listener) {
        this.context=context;
        this.listener=listener;
    }
    boolean recording() { return recorder!=null; }
    boolean localRecording() { return temporary!=null && !recording(); }
    private final Runnable tick=new Runnable() {
        public void run() {
            if(recording()) position=(int)(SystemClock.elapsedRealtime()-started);
            else if(playing) position=player.getCurrentPosition();
            else return;
            listener.onTime();
            timer.postDelayed(this,40);
        }
    };
    void clear() {
        timer.removeCallbacks(tick);
        if(player!=null) player.release();
        if(recorder!=null) recorder.release();
        if(temporary!=null) temporary.delete();
        player=null;
        recorder=null;
        temporary=null;
        clip=null;
        ready=playing=unsaved=false;
        position=duration=0;
        mark=-1;
    }
    String localName() {
        return localRecording()?temporary.getName():null;
    }
    void restore(File source,boolean pending) {
        temporary=source;
        unsaved=pending;
        open(Uri.fromFile(source));
    }
    void release(boolean preserve) {
        if(preserve) temporary=null;
        clear();
    }
    void record() {
        clear();
        try {
            temporary=File.createTempFile("voice-",".m4a",context.getCacheDir());
            recorder=new MediaRecorder();
            recorder.setAudioSource(MediaRecorder.AudioSource.MIC);
            recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
            recorder.setAudioEncoder(MediaRecorder.AudioEncoder.AAC);
            recorder.setAudioSamplingRate(44100);
            recorder.setAudioEncodingBitRate(96000);
            recorder.setOutputFile(temporary);
            recorder.setOnErrorListener((source,what,extra)->{
                if(recorder==source) { clear(); listener.onState("Запись прервана. Проверьте микрофон и свободное место."); }
            });
            recorder.prepare();
            recorder.start();
            started=SystemClock.elapsedRealtime();
            listener.onState("Идёт запись");
            timer.post(tick);
        } catch(Exception error) {
            clear();
            listener.onState("Не удалось включить микрофон.");
        }
    }
    void stop() {
        if(!recording()) { pause(); seek(0); return; }
        try {
            recorder.stop();
            recorder.release();
            recorder=null;
            timer.removeCallbacks(tick);
            unsaved=true;
            position=0;
            open(Uri.fromFile(temporary));
        } catch(RuntimeException error) {
            clear();
            listener.onState("Запись слишком короткая или микрофон недоступен.");
        }
    }
    void open(Uri uri) {
        clip=uri;
        player=new MediaPlayer();
        player.setOnPreparedListener(mp->{
            if(player!=mp) return;
            duration=Math.max(0,mp.getDuration());
            ready=true;
            if(mark>duration) mark=-1;
            listener.onState(TapeView.stamp(duration)+(localRecording()?"   Запись во временной памяти":"   Файл открыт"));
        });
        player.setOnCompletionListener(mp->{
            if(mp!=player) return;
            playing=false;
            timer.removeCallbacks(tick);
            position=duration;
            listener.onState(null);
        });
        player.setOnErrorListener((mp,what,extra)->{
            if(mp==player) playbackError();
            return true;
        });
        try {
            player.setDataSource(context,uri);
            player.prepareAsync();
            listener.onState("Открываем запись…");
        } catch(Exception error) { playbackError(); }
    }
    private void playbackError() {
        timer.removeCallbacks(tick);
        ready=playing=false;
        player.release();
        player=null;
        listener.onState("Предпросмотр недоступен. Можно попробовать расшифровать файл.");
    }
    void seek(int ms) {
        if(!ready) return;
        position=Math.min(Math.max(0,ms),duration);
        player.seekTo(position,MediaPlayer.SEEK_CLOSEST);
        listener.onTime();
    }
    void pause() {
        if(!playing) return;
        player.pause();
        timer.removeCallbacks(tick);
        playing=false;
        listener.onState(null);
    }
    void toggle() {
        if(!ready) return;
        if(playing) { pause(); return; }
        if(position>=duration) seek(0);
        player.start();
        playing=true;
        listener.onState(null);
        timer.post(tick);
    }
}
