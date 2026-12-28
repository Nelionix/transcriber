package io.github.nelionix.transcriber;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import org.json.JSONArray;
import org.json.JSONObject;

final class TinyASR implements SpeechEngine {
    static { System.loadLibrary("tinyasr"); }
    private static native long load(String weights,String vad);
    private static native long start(long model,String language,float[] pcm);
    private static native byte[] next(long file);
    private static native void finish(long file);
    private static native void release(long model);
    private final String language;
    private long model;

    TinyASR(String weights,String vad,String language) throws IOException {
        this.language=language;
        model=load(weights,vad);
        if(model==0) throw new IOException("TinyASR");
    }

    @Override public String recognize(float[] pcm) throws Exception {
        long file=start(model,language,pcm);
        if(file==0) throw new IOException("TinyASR: "+language);
        try {
            StringBuilder result=new StringBuilder();
            for(byte[] bytes;(bytes=next(file))!=null;) {
                if(Thread.currentThread().isInterrupted()) throw new InterruptedException();
                JSONArray words=new JSONArray(new String(bytes,StandardCharsets.UTF_8));
                for(int i=0;i<words.length();i++) {
                    JSONObject word=words.getJSONObject(i);
                    if(result.length()>0&&!word.optBoolean("join")) result.append(' ');
                    result.append(word.getString("text"));
                }
            }
            return result.toString();
        } finally { finish(file); }
    }

    @Override public void close() {
        release(model);
        model=0;
    }
}
