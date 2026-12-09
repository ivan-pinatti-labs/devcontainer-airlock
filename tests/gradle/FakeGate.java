// The mirror's gate, as far as Gradle sees it, for tests/gradle/run.sh: a
// plain http server that serves /maven/<route>/<path> from one fixture
// repository and writes one line per request, saying whether the request
// carried credentials. Run as a single file source (Java 11):
//   java FakeGate.java PORT REPOSITORY LOG

import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;

public class FakeGate {
    public static void main(String[] args) throws Exception {
        int port = Integer.parseInt(args[0]);
        Path root = Paths.get(args[1]).toAbsolutePath().normalize();
        Path log = Paths.get(args[2]);
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", port), 0);
        server.createContext("/", exchange -> {
            String method = exchange.getRequestMethod();
            String path = exchange.getRequestURI().getPath();
            String auth = exchange.getRequestHeaders().containsKey("Authorization") ? "auth" : "anonymous";
            synchronized (FakeGate.class) {
                Files.write(log, (method + " " + path + " " + auth + "\n").getBytes(StandardCharsets.UTF_8),
                        StandardOpenOption.CREATE, StandardOpenOption.APPEND);
            }
            // What the real gate answers on a Maven route when its backend
            // asks for credentials: a 403 with no challenge. And, to show the
            // tests would see a leak, what it never answers: a 401 challenge.
            if (path.contains("/denied/")) {
                exchange.sendResponseHeaders(403, -1);
                exchange.close();
                return;
            }
            if (path.contains("/challenge/")) {
                exchange.getResponseHeaders().add("WWW-Authenticate", "Basic realm=\"backend\"");
                exchange.sendResponseHeaders(401, -1);
                exchange.close();
                return;
            }
            // /maven/<route>/<path in the repository>
            String[] parts = path.split("/", 4);
            Path file = parts.length == 4 ? root.resolve(parts[3]).normalize() : null;
            if (file != null && file.startsWith(root) && Files.isRegularFile(file)) {
                byte[] body = Files.readAllBytes(file);
                boolean head = method.equals("HEAD");
                exchange.sendResponseHeaders(200, head ? -1 : body.length);
                if (!head) {
                    exchange.getResponseBody().write(body);
                }
            } else {
                exchange.sendResponseHeaders(404, -1);
            }
            exchange.close();
        });
        server.start();
        System.out.println("fake gate: listening on " + port);
    }
}
