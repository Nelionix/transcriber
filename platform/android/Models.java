package io.github.nelionix.transcriber;

import java.io.*;
import java.net.*;
import java.nio.file.*;
import java.security.*;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;

/** Only URLs from the pinned model catalogue can enter the network path. */
final class Models {
    static final class Part {
        final String name, hash;
        final int size;
        Part(String name,int size,String hash) {
            this.name=name; this.size=size; this.hash=hash;
        }
    }

    static final class Model {
        final String version, url, language, label;
        final Part weights, companion;
        Model(String version,String revision,Part weights,Part companion) {
            this.version=version;
            this.language=null;
            this.label="GigaAM "+version+" E2E CTC   ·   INT8";
            this.url="https://huggingface.co/istupakov/gigaam-"+version+"-onnx/resolve/"+revision+"/";
            this.weights=weights; this.companion=companion;
        }
        Model(String version,String language,String label,Part weights,Part vad) {
            this.version=version;
            this.url=TinyCatalog.URL;
            this.language=language;
            this.label=label;
            this.weights=weights; this.companion=vad;
        }
        String title() { return language==null?label:"TinyASR · "+label+"   ·   INT4"; }
        int bytes() { return weights.size+companion.size; }
    }

    static final Model[] GIGA={
        new Model("v4","ca06ac6f19de8e321a12e6a7804fc0975a04d293",
            new Part("v4_ctc.int8.onnx",250327515,"a04c2a07281a90761390fba587c53770ceb8b0888fce43b3f0e1e4ddfe800190"),
            new Part("v4_ctc_e2e_vocab.txt",843,"c6a37fab667d53c37e66835c90083808daa116c3993c5e93ce518b5a3896de6e")),
        new Model("v3","7f6d12bba540bd0b3bb1c198ad18d7e5b0f043c2",
            new Part("v3_e2e_ctc.int8.onnx",224893347,"2e3fcb7a7b66030336fd10c2fcfb033bd1dc7e1bf238fe5cfd83b1d0cfc9d28e"),
            new Part("v3_e2e_ctc_vocab.txt",2007,"142de7570b3de5b3035ce111a89c228e80e6085273731d944093ddf24fa539cd"))
    };
    static final Model[] ALL;
    static {
        ALL=Arrays.copyOf(GIGA,GIGA.length+TinyCatalog.LANGUAGES.length);
        System.arraycopy(TinyCatalog.LANGUAGES,0,ALL,GIGA.length,TinyCatalog.LANGUAGES.length);
    }
    interface Progress { void report(int done,int total); }
    private final Path folder;

    Models(Path folder) { this.folder=folder; }
    Path path(Part part) { return folder.resolve(part.name); }
    private boolean present(Part p) { return path(p).toFile().length()==p.size; }
    boolean installed(Model m) { return present(m.weights)&&present(m.companion); }

    private static String hex(MessageDigest digest) {
        StringBuilder text=new StringBuilder();
        for(byte b:digest.digest()) text.append(String.format(Locale.ROOT,"%02x",b&255));
        return text.toString();
    }
    private static void check() throws InterruptedIOException {
        if(Thread.currentThread().isInterrupted()) throw new InterruptedIOException();
    }
    private boolean valid(Part part) throws Exception {
        if(!present(part)) return false;
        MessageDigest hash=MessageDigest.getInstance("SHA-256");
        try(InputStream in=Files.newInputStream(path(part))) {
            byte[] buf=new byte[65536];
            for(int n;(n=in.read(buf))!=-1;) { check(); hash.update(buf,0,n); }
        }
        return part.hash.equals(hex(hash));
    }
    void verify(Model model) throws Exception {
        if(!valid(model.weights)||!valid(model.companion)) throw new IOException("SHA-256");
    }

    // Local imports are identified by their contents. Never trust a document's filename.
    Model install(InputStream in, Part expected, int offset, int total, Progress progress) throws Exception {
        if(in==null) throw new IOException();
        Path tmp=Files.createTempFile(folder,"weights-",".part");
        try {
            MessageDigest hash=MessageDigest.getInstance("SHA-256");
            int size=0;
            try(OutputStream out=Files.newOutputStream(tmp)) {
                byte[] buf=new byte[65536];
                int last=-1;
                for(int n;(n=in.read(buf))!=-1;) {
                    check();
                    if((size+=n)>(expected==null?ALL[0].weights.size:expected.size)) throw new IOException("size");
                    hash.update(buf,0,n);
                    out.write(buf,0,n);
                    if(progress!=null && (size>>19)!=last) {
                        last=size>>19;
                        progress.report(offset+size,total);
                    }
                }
            }
            check();
            String digest=hex(hash);
            for(Model model:ALL) for(Part part:new Part[]{model.weights,model.companion}) {
                if((expected==null||expected==part)&&part.size==size&&part.hash.equals(digest)) {
                    Files.move(tmp,path(part),StandardCopyOption.REPLACE_EXISTING,StandardCopyOption.ATOMIC_MOVE);
                    // Shared VAD cannot identify a language pack on its own.
                    return part==TinyCatalog.VAD ? null : model;
                }
            }
            throw new IOException("SHA-256");
        } finally { Files.deleteIfExists(tmp); }
    }

    static boolean trusted(URL url) {
        String host=url.getHost().toLowerCase(Locale.ROOT);
        return url.getProtocol().equals("https") && url.getUserInfo()==null &&
            (url.getPort()==-1||url.getPort()==443) &&
            (host.equals("huggingface.co")||host.endsWith(".huggingface.co")||host.endsWith(".hf.co"));
    }
    private void fetch(Model model,Part part,int offset,Progress progress) throws Exception {
        URL url=new URL(model.url+part.name);
        for(int hops=0;hops<6;hops++) {
            check();
            if(!trusted(url)) throw new IOException("host");
            HttpsURLConnection http=(HttpsURLConnection)url.openConnection();
            try {
                http.setInstanceFollowRedirects(false);
                http.setUseCaches(false);
                http.setConnectTimeout(15000);
                http.setReadTimeout(20000);
                http.setRequestProperty("Accept-Encoding","identity");
                int code=http.getResponseCode();
                if(code==301||code==302||code==303||code==307||code==308) {
                    String redirect=http.getHeaderField("Location");
                    if(redirect==null) throw new IOException();
                    url=new URL(url,redirect);
                    continue;
                }
                if(code!=200) throw new IOException("HTTP "+code);
                try(InputStream in=http.getInputStream()) {
                    install(in,part,offset,model.bytes(),progress);
                }
                return;
            } finally { http.disconnect(); }
        }
        throw new IOException("redirects");
    }
    void download(Model model, Progress progress) throws Exception {
        int done=0;
        for(Part part:new Part[]{model.companion,model.weights}) {
            if(!valid(part)) {
                if(folder.toFile().getUsableSpace()<part.size+1048576L) throw new IOException("space");
                fetch(model,part,done,progress);
            }
            done+=part.size;
            progress.report(done,model.bytes());
        }
    }
}
