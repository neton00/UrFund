import SwiftUI
import Observation

@main
@MainActor
struct UrFundApp: App {
    @State private var store = AppStore()

    var body: some Scene {
        WindowGroup {
            Group {
                if let member = store.member {
                    TabView {
                        NavigationStack { RecommendationScreen(store: store) }
                            .tabItem { Label("펀드 비교", systemImage: "arrow.left.arrow.right") }
                        NavigationStack { FundsScreen(store: store) }
                            .tabItem { Label("상품", systemImage: "magnifyingglass") }
                        NavigationStack { AccountScreen(store: store, initialName: member.displayName) }
                            .tabItem { Label("내 계정", systemImage: "person.crop.circle") }
                        if member.isAdmin {
                            NavigationStack { MembersScreen(store: store) }
                                .tabItem { Label("회원 관리", systemImage: "person.2") }
                        }
                    }
                } else {
                    AuthScreen(store: store)
                }
            }
            .task {
                await store.restoreSession()
            }
            .tint(Color(red: 0.06, green: 0.36, blue: 0.28))
            .alert("UrFund", isPresented: Binding(
                get: { store.notice != nil },
                set: { if !$0 { store.notice = nil } }
            )) {
                Button("확인", role: .cancel) {}
            } message: {
                Text(store.notice ?? "")
            }
        }
    }
}

@MainActor
@Observable
final class AppStore {
    var member: Member?
    var notice: String?
    var busy = false
    var openRegistration = false
    private(set) var sessionLoaded = false
    let api = UrFundAPI()

    func restoreSession() async {
        await perform {
            member = try await api.refresh()
            openRegistration = api.openRegistration
            sessionLoaded = true
        }
    }

    func perform(_ work: @MainActor () async throws -> Void) async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        do {
            try await work()
        } catch {
            if (error as? APIError)?.status == 401 { member = nil }
            notice = error.localizedDescription
        }
    }
}

private struct AuthScreen: View {
    let store: AppStore
    @State private var registering = false
    @State private var username = ""
    @State private var displayName = ""
    @State private var password = ""

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    if registering { TextField("표시 이름", text: $displayName) }
                    TextField("아이디", text: $username)
                        .textContentType(.username)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    SecureField("비밀번호", text: $password)
                        .textContentType(registering ? .newPassword : .password)
                } header: {
                    Text(registering ? "회원가입" : "로그인")
                }
                Section {
                    Button(registering ? "가입하기" : "로그인") {
                        Task {
                            await store.perform {
                                if registering {
                                    try await store.api.register(username: username, displayName: displayName, password: password)
                                    registering = false
                                    password = ""
                                    store.notice = "가입이 완료됐어요. 로그인해 주세요."
                                } else {
                                    store.member = try await store.api.login(username: username, password: password)
                                    password = ""
                                }
                            }
                        }
                    }
                    .disabled(store.busy || username.isEmpty || password.isEmpty || (registering && displayName.isEmpty))
                    if store.openRegistration {
                        Button(registering ? "로그인으로 돌아가기" : "회원가입") {
                            registering.toggle()
                            password = ""
                        }
                        .disabled(store.busy)
                    }
                    if !store.sessionLoaded {
                        Button("서버 연결 다시 시도") {
                            Task { await store.restoreSession() }
                        }
                        .disabled(store.busy)
                    }
                }
            }
            .navigationTitle("UrFund")
        }
    }
}

private struct RecommendationScreen: View {
    let store: AppStore
    @State private var draft = ""
    @State private var turns: [ChatTurn] = []
    @State private var continuation: String?
    @FocusState private var editing: Bool
    private let examples = ["안정적으로 수익을 얻고 싶어요", "배당주 펀드를 비교하고 싶어요"]

    private struct ChatTurn: Identifiable {
        let id = UUID()
        let message: String
        let reply: FundComparison
    }

    var body: some View {
        ScrollViewReader { reader in
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if turns.isEmpty {
                        Text("투자 목표와 조건을 알려 주세요. 필요한 내용을 더 물어보고 후보를 좁혀 드려요.")
                            .foregroundStyle(.secondary)
                    }
                    ForEach(turns) { turn in
                        VStack(alignment: .trailing, spacing: 4) {
                            Text("나").font(.caption).foregroundStyle(.secondary)
                            Text(turn.message).textSelection(.enabled)
                        }
                        .padding(12)
                        .background(Color.accentColor.opacity(0.12), in: RoundedRectangle(cornerRadius: 14))
                        .frame(maxWidth: .infinity, alignment: .trailing)
                        replyView(turn.reply)
                    }
                    if let criteria = turns.last?.reply.criteria {
                        criteriaView(criteria)
                    }
                    ForEach(turns.last?.reply.suggestions ?? (turns.isEmpty ? examples : []), id: \.self) { suggestion in
                        Button(suggestion) {
                            if turns.isEmpty {
                                draft = suggestion
                                editing = true
                            } else {
                                send(suggestion)
                            }
                        }
                        .buttonStyle(.bordered)
                        .disabled(store.busy)
                    }
                    Color.clear.frame(height: 1).id("chat-bottom")
                }
                .padding()
            }
            .onChange(of: turns.count) { _, _ in
                withAnimation { reader.scrollTo("chat-bottom", anchor: .bottom) }
            }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) { composer }
        .navigationTitle("AI 펀드 추천")
        .toolbar {
            Button("새 대화") {
                turns = []
                continuation = nil
                draft = ""
            }
            .disabled(store.busy)
        }
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 6) {
            Divider()
            ZStack(alignment: .topLeading) {
                if draft.isEmpty {
                    Text("투자 목표와 조건을 입력하세요")
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 8).padding(.top, 10)
                        .allowsHitTesting(false)
                }
                TextEditor(text: $draft)
                    .scrollContentBackground(.hidden)
                    .frame(height: 100)
                    .focused($editing)
                    .accessibilityLabel("투자 목표와 조건")
            }
            .background(.background, in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(.quaternary))
            HStack {
                Text("\(draft.count.formatted()) / 3,000").font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button(store.busy ? "응답 중…" : "보내기") { send(draft) }
                    .buttonStyle(.borderedProminent)
                    .disabled(store.busy || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || draft.count > 3000)
            }
        }
        .padding(.horizontal)
        .padding(.bottom, 8)
        .background(.regularMaterial)
    }

    private func replyView(_ reply: FundComparison) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("UrFund").font(.caption).foregroundStyle(.secondary)
            if let message = reply.message { Text(message) }
            if let explanation = reply.explanation { Text(explanation) }
            ForEach(reply.candidates ?? []) { fund in
                VStack(alignment: .leading, spacing: 4) {
                    Text("\(fund.productId) \(fund.productName)").font(.headline)
                    if fund.productId == reply.selectedId {
                        Text("질문 조건에 맞는 후보").font(.footnote)
                    }
                    Text("\(fund.productType) / \(fund.riskGradeLabel) / 만기 \(fund.maturityType)")
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(10)
                .background(.background, in: RoundedRectangle(cornerRadius: 10))
            }
            if let candidates = reply.candidates, !candidates.isEmpty {
                Text(candidates.allSatisfy { $0.sourceDatasetId == 0 }
                     ? "가상 시연 데이터" : "출처: AI Hub 금융상품·서비스 및 소비자 특성 데이터")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            if let date = reply.catalogAsOf { LabeledContent("카탈로그 기준일", value: date) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(.quaternary, in: RoundedRectangle(cornerRadius: 14))
    }

    private func criteriaView(_ criteria: FundComparison.Criteria) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text("반영한 조건").font(.subheadline.weight(.semibold))
            if let priority = criteria.priority {
                LabeledContent("우선순위", value: priority == "risk_grade" ? "낮은 위험" : "짧은 만기")
            }
            if let type = criteria.productType { LabeledContent("상품 유형", value: type) }
            if let keyword = criteria.keyword { LabeledContent("관심 상품", value: keyword) }
            if let matches = criteria.catalogMatchCount {
                LabeledContent("카탈로그 검색 결과", value: "\(matches.formatted())건")
            }
            if !criteria.constraints.isEmpty {
                LabeledContent("필수 조건", value: criteria.constraints.map(\.label).joined(separator: ", "))
            }
            LabeledContent("비교 가능한 후보", value: "\(criteria.candidateCount.formatted())건")
        }
        .font(.footnote)
    }

    private func send(_ value: String) {
        let message = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !message.isEmpty, message.count <= 3000 else { return }
        Task {
            await store.perform {
                let reply = try await store.api.converse(message: message, continuation: continuation)
                continuation = reply.conversationToken
                turns.append(ChatTurn(message: message, reply: reply))
                draft = ""
                editing = false
            }
        }
    }
}

private struct FundsScreen: View {
    let store: AppStore
    @State private var results: FundResults?
    @State private var query = ""
    @State private var type = ""
    @State private var risk: Int? = nil

    var body: some View {
        List {
            Section {
                TextField("예: 배당주, 채권", text: $query)
                    .accessibilityLabel("상품명 또는 투자전략 검색어")
                    .submitLabel(.search)
                    .onSubmit { Task { await search() } }
                Picker("상품 유형", selection: $type) {
                    Text("전체").tag("")
                    ForEach(["주식형", "채권형", "재간접", "단기금융", "파생형", "퇴직연금"], id: \.self) {
                        Text($0).tag($0)
                    }
                }
                Picker("위험등급", selection: $risk) {
                    Text("전체").tag(nil as Int?)
                    ForEach(1...6, id: \.self) { Text("\($0)등급").tag(Optional($0)) }
                }
                Button("검색") { Task { await search() } }.disabled(store.busy)
            }
            if let results {
                Section("상품 \(results.total)건 · \(results.funds.count)건 표시") {
                    if results.funds.isEmpty { Text("검색 조건에 해당하는 상품이 없어요.") }
                    ForEach(results.funds) { fund in
                        DisclosureGroup {
                            LabeledContent("만기", value: fund.maturityType)
                            LabeledContent("원금보장", value: fund.protectedType)
                        } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(fund.productName).font(.headline)
                                Text("\(fund.productType) · \(fund.riskGradeLabel)").font(.subheadline).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
                if results.page > 1 || results.hasNext {
                    Section {
                        HStack {
                            Button("이전") { Task { await search(page: results.page - 1) } }
                                .disabled(store.busy || results.page <= 1)
                            Spacer()
                            Text("\(results.page)페이지")
                            Spacer()
                            Button("다음") { Task { await search(page: results.page + 1) } }
                                .disabled(store.busy || !results.hasNext)
                        }
                        .buttonStyle(.borderless)
                    }
                }
                if !results.funds.isEmpty {
                    Section {
                        Text(results.funds.allSatisfy { $0.sourceDatasetId == 0 }
                             ? "가상 시연 데이터"
                             : "출처 · 한국지능정보사회진흥원 AI Hub")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
            }
        }
        .navigationTitle("펀드 상품")
        .task { if results == nil { await search() } }
    }

    private func search(page: Int = 1) async {
        await store.perform { results = try await store.api.funds(query: query, type: type, risk: risk, page: page) }
    }
}

private struct AccountScreen: View {
    let store: AppStore
    @State private var name: String
    @State private var current = ""
    @State private var replacement = ""

    init(store: AppStore, initialName: String) {
        self.store = store
        _name = State(initialValue: initialName)
    }

    var body: some View {
        Form {
            Section("프로필") {
                LabeledContent("아이디", value: store.member?.username ?? "")
                TextField("표시 이름", text: $name)
            }
            Section("비밀번호 변경") {
                SecureField("현재 비밀번호", text: $current).textContentType(.password)
                SecureField("새 비밀번호", text: $replacement).textContentType(.newPassword)
            }
            Section {
                Button("변경 사항 저장") {
                    Task {
                        await store.perform {
                            store.member = try await store.api.updateAccount(name: name, current: current, replacement: replacement)
                            current = ""
                            replacement = ""
                            store.notice = "계정 정보를 저장했어요."
                        }
                    }
                }
                Button("로그아웃", role: .destructive) {
                    Task {
                        await store.perform {
                            try await store.api.logout()
                            store.member = nil
                        }
                    }
                }
            }.disabled(store.busy)
        }
        .navigationTitle("내 계정")
    }
}

private struct MembersScreen: View {
    let store: AppStore
    @State private var members: [Member] = []

    var body: some View {
        List(members) { member in
            HStack {
                VStack(alignment: .leading) {
                    Text(member.displayName).font(.headline)
                    Text("\(member.username) · \(member.isAdmin ? "관리자" : (member.active ? "활성" : "비활성"))")
                        .font(.subheadline).foregroundStyle(.secondary)
                }
                Spacer()
                if !member.isAdmin {
                    Button(member.active ? "비활성화" : "활성화") {
                        Task {
                            await store.perform {
                                try await store.api.setActive(!member.active, for: member)
                                members = try await store.api.members()
                            }
                        }
                    }.buttonStyle(.borderless).disabled(store.busy)
                }
            }
        }
        .navigationTitle("회원 관리")
        .task { await reload() }
        .refreshable { await reload() }
    }

    private func reload() async {
        await store.perform { members = try await store.api.members() }
    }
}
