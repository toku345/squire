type t = { key : string }
type intent = Active_work | Unsupported

type error =
  | Invalid_question
  | Timeout
  | Connection
  | Http of int
  | Invalid_response

let from_environment () =
  let name = "TYPESAFE_API_KEY" in
  match Sys.getenv_opt name with
  | None -> None
  | Some key ->
      Unix.putenv name "";
      if key <> "" && String.for_all (fun c -> c >= '!' && c <= '~') key then
        Some { key }
      else None

let model = "jev-1.14.0"

let request_body question =
  let open Yojson.Safe in
  to_string
    (`Assoc
       [
         ("model", `String model);
         ("state", `String question);
         ( "questions",
           `Assoc
             [
               ( "active_work",
                 `Assoc
                   [
                     ("type", `String "noul");
                     ( "instructions",
                       `String
                         "この入力は、現在進行中の仕事の一覧や、各仕事について記録済みの次のアクションを確認するだけの依頼ですか？"
                     );
                     ( "criteria",
                       `Assoc
                         [
                           ("true", `String "進行中の仕事全体について、一覧や記録済みの次のアクションを尋ねている");
                           ( "false",
                             `String "更新を含む依頼、別の状態、個別の仕事、優先順位の提案、何の仕事か明確でない質問"
                           );
                         ] );
                   ] );
             ] );
       ])

let parse_response output =
  try
    let separator = String.rindex output '\n' in
    let code =
      String.sub output (separator + 1) (String.length output - separator - 1)
    in
    match int_of_string_opt code with
    | Some 200 when code = "200" ->
        let body = Util.json (String.sub output 0 separator) in
        let answer = Util.member "active_work" (Util.member "answers" body) in
        let score = Util.number (Util.member "noul" answer) in
        if
          Util.member "model" body <> `String model
          || Util.member "type" answer <> `String "noul"
          || not (Float.is_finite score && 0. <= score && score <= 1.)
        then Error Invalid_response
        else Ok (if score >= 0.7 then Active_work else Unsupported)
    | Some code when 100 <= code && code <= 599 -> Error (Http code)
    | _ -> Error Invalid_response
  with Not_found | Util.Error _ -> Error Invalid_response

let classify t question =
  let question = String.trim question in
  if
    question = ""
    || String.length question > 4096
    || not (String.is_valid_utf_8 question)
  then Error Invalid_question
  else
    (* The JSON body is itself quoted as a curl config value. *)
    let quote value = Yojson.Safe.to_string (`String value) in
    let config =
      Printf.sprintf "header = %s\ndata-binary = %s\n"
        (quote ("Authorization: Bearer " ^ t.key))
        (quote (request_body question))
    in
    let args =
      [
        "--disable";
        "--silent";
        "--config";
        "-";
        "--max-time";
        "10";
        "--header";
        "Content-Type: application/json";
        "--write-out";
        "\n%{http_code}";
        "--url";
        "https://api.typesafe.ai/v1/systemone";
      ]
    in
    match Process.run_with_input ~timeout:12. "curl" args config with
    | Unix.WEXITED 0, output -> parse_response output
    | Unix.WEXITED 28, _ | (exception Lwt_unix.Timeout) -> Error Timeout
    | _, _ | (exception (Unix.Unix_error _ | Sys_error _ | Util.Error _)) ->
        Error Connection
