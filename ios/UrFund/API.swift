import Foundation

struct Member: Decodable, Identifiable {
    let id: Int
    let username: String
    let displayName: String
    let role: String
    let active: Bool

    var isAdmin: Bool { role == "admin" }
}

struct Fund: Decodable, Identifiable {
    let productId: String
    let productName: String
    let productType: String
    let riskGradeLabel: String
    let maturityType: String
    let protectedType: String
    let sourceDatasetId: Int

    var id: String { productId }
}

struct FundResults: Decodable {
    let total: Int
    let funds: [Fund]
    let page: Int
    let hasNext: Bool
}

struct SessionInfo: Decodable {
    let member: Member?
    let csrfToken: String
    let openRegistration: Bool?
}

struct FundComparison: Decodable {
    let status: String
    let message: String?
    let selectedId: String?
    let candidates: [Fund]?
    let explanation: String?
    let explanationSource: String?
    let catalogAsOf: String?
    let constraints: [Filter]?
    let conversationToken: String?
    let suggestions: [String]?
    let criteria: Criteria?

    struct Criteria: Decodable {
        let priority: String?
        let productType: String?
        let keyword: String?
        let catalogMatchCount: Int?
        let constraints: [Filter]
        let candidateCount: Int
    }

    struct Filter: Decodable, Hashable {
        let field: String
        let op: String
        let value: Int

        var label: String {
            let operatorLabel = ["eq": "", "gte": " 이상", "lte": " 이하"][op] ?? ""
            let fieldLabel = field == "risk_grade" ? "위험등급" : "만기"
            let unit = field == "risk_grade" ? "등급" : "개월"
            return "\(fieldLabel) \(value)\(unit)\(operatorLabel)"
        }
    }
}

private struct MemberResults: Decodable { let members: [Member] }
private struct APIMessage: Decodable { let message: String }
private struct APIErrorMessage: Decodable { let error: String }

struct APIError: LocalizedError {
    let errorDescription: String?
    let status: Int?

    init(_ description: String, status: Int? = nil) {
        errorDescription = description
        self.status = status
    }
}

@MainActor
final class UrFundAPI {
    private let baseURL: URL?
    private let session = URLSession(configuration: .ephemeral)
    private let decoder: JSONDecoder = {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }()
    private var token: String?
    private(set) var openRegistration = false

    init() {
        let value = Bundle.main.object(forInfoDictionaryKey: "UrFundAPIBaseURL") as? String
        baseURL = value.flatMap(URL.init(string:))
    }

    func refresh() async throws -> Member? {
        let state: SessionInfo = try await send("api/session")
        token = state.csrfToken
        openRegistration = state.openRegistration ?? false
        return state.member
    }

    func register(username: String, displayName: String, password: String) async throws {
        let _: APIMessage = try await send("api/register", body: [
            "username": username, "display_name": displayName, "password": password,
        ])
    }

    func login(username: String, password: String) async throws -> Member {
        let state: SessionInfo = try await send("api/login", body: [
            "username": username, "password": password,
        ])
        token = state.csrfToken
        guard let member = state.member else { throw APIError("로그인 정보가 없습니다.") }
        return member
    }

    func logout() async throws {
        let state: SessionInfo = try await send("api/logout", body: [:])
        token = state.csrfToken
    }

    func updateAccount(name: String, current: String, replacement: String) async throws -> Member? {
        let _: APIMessage = try await send("api/account", body: [
            "display_name": name, "current_password": current, "new_password": replacement,
        ])
        return try await refresh()
    }

    func funds(query: String, type: String, risk: Int?, page: Int = 1) async throws -> FundResults {
        let filters = [
            URLQueryItem(name: "q", value: query),
            URLQueryItem(name: "type", value: type),
            URLQueryItem(name: "risk", value: risk.map { String($0) }),
            URLQueryItem(name: "page", value: String(page)),
        ].filter { !($0.value ?? "").isEmpty }
        return try await send("api/funds", query: filters)
    }

    func converse(message: String, continuation: String?) async throws -> FundComparison {
        var body = ["message": message]
        if let continuation { body["conversation_token"] = continuation }
        return try await send("api/conversation", body: body)
    }

    func members() async throws -> [Member] {
        let result: MemberResults = try await send("api/admin/members")
        return result.members
    }

    func setActive(_ active: Bool, for member: Member) async throws {
        let _: APIMessage = try await send("api/admin/members/\(member.id)/status", body: [
            "action": active ? "enable" : "disable",
        ])
    }

    private func send<T: Decodable>(
        _ path: String,
        body: [String: String]? = nil,
        query: [URLQueryItem] = []
    ) async throws -> T {
        #if DEBUG
        let allowedSchemes = ["http", "https"]
        #else
        let allowedSchemes = ["https"]
        #endif
        guard let baseURL, allowedSchemes.contains(baseURL.scheme ?? ""),
              let host = baseURL.host, !host.isEmpty
        else { throw APIError("앱의 API 서버 주소를 확인해 주세요.") }
        let endpoint = path.split(separator: "/").reduce(baseURL) { url, component in
            url.appendingPathComponent(String(component), isDirectory: false)
        }
        guard var parts = URLComponents(url: endpoint, resolvingAgainstBaseURL: false)
        else { throw APIError("API 요청 주소가 올바르지 않습니다.") }
        if !query.isEmpty { parts.queryItems = query }
        guard let url = parts.url else { throw APIError("API 요청 주소가 올바르지 않습니다.") }
        let timeout: TimeInterval = path == "api/conversation" ? 60 : 15
        var request = URLRequest(url: url, timeoutInterval: timeout)
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            let originToken: String
            if let token {
                originToken = token
            } else {
                let state: SessionInfo = try await send("api/session")
                token = state.csrfToken
                openRegistration = state.openRegistration ?? false
                originToken = state.csrfToken
            }
            request.httpMethod = "POST"
            request.httpBody = try JSONEncoder().encode(body)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.setValue(originToken, forHTTPHeaderField: "X-CSRFToken")
            request.setValue(baseURL.absoluteString, forHTTPHeaderField: "Referer")
        }
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw APIError("서버 응답을 확인할 수 없어요.") }
        guard (200..<300).contains(http.statusCode) else {
            let error = try? decoder.decode(APIErrorMessage.self, from: data)
            if http.statusCode == 400 || http.statusCode == 401 { token = nil }
            throw APIError(error?.error ?? "요청이 실패했어요. (\(http.statusCode))", status: http.statusCode)
        }
        return try decoder.decode(T.self, from: data)
    }
}
